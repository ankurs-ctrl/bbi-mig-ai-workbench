import { hasMappingDefinition } from './row-validation-state';
import { validationDigest } from './validation-context';
import { referencedSqlProjectValues } from '../mapping/project-attribute-utils';
import type { DatabaseNode, DerivedSource, JoinConfig, MappingState, TableNode } from "@/features/sttm/types/sttm.types";
import {
  resolveSelectedSourceTables,
  resolveSelectedTargetTable,
} from "@/features/sttm/shared/sttm-selection-utils";

/** Entry kind written to the snapshot's `validation_history`. */
export const MAPPING_SQL_VALIDATION_KIND = "mapping_sql_validation";

/** One-shot sessionStorage hint: which tab the mapping page should open on. */
export const OPEN_MAPPING_TAB_STORAGE_KEY = "sttm:open-mapping-tab";

type ValidationSignatureInput = {
  projectId?: string | null;
  firmValues?: unknown;
  semanticContext?: unknown;
  sourceAttributeGroups?: unknown;
  targetAttributeGroup?: unknown;
  sourceQuerySql?: string;
  sourceQueryModifiers?: unknown;
  validationValuesSignature?: string | null;
  mappingSql?: string;
  mappingPreviewSql?: string;
  mappingSqlVariant?: string | null;
  compiledMappingSql?: string;
  compiledMappingScriptSql?: string;
  compiledMappingReady?: boolean;
  compiledMappingPreviewSql?: string;
  compiledMappingContextHash?: string | null;
  pendingManualEditSnapshots?: Record<string, unknown>;
  sourceDatabases: DatabaseNode[];
  sources: TableNode[];
  targetDatabases: DatabaseNode[];
  targets: TableNode[];
  drivingTableId: string | null;
  derivedSources: DerivedSource[];
  relationships: JoinConfig[];
  mappings: MappingState[];
  sourceFilterSql: string;
  sourceGroupBySql: string;
  sourceOrderBySql: string;
};

/** Includes live compiler context for discarding outdated validation responses and reading legacy receipts. */
export function computeMappingValidationRequestSignature(state: ValidationSignatureInput): string {
  const sources = resolveSelectedSourceTables(state)
    .map((table) => table.qualifiedName)
    .sort();
  const target = resolveSelectedTargetTable(state)?.qualifiedName ?? null;
  const derived = state.derivedSources
    .filter((source) => source.isSelected)
    .map((source) => ({ id: source.id, sql: source.sqlText ?? "" }))
    .sort((left, right) => left.id.localeCompare(right.id));
  const mappings = state.mappings
    .filter(hasMappingDefinition)
    .map((mapping) => ({
      targetColumn: mapping.targetColumn,
      targetSqlName: mapping.targetSqlName,
      attributeName: mapping.attributeName,
      nlRule: mapping.nlRule,
      targetType: mapping.targetType,
      sourceColumn: mapping.sourceColumn,
      sourceColumns: mapping.sourceColumns,
      mappingMode: mapping.mappingMode,
      constantValue: mapping.constantValue,
      expression: mapping.expression,
      rule: mapping.rule,
      sourceDependencies: mapping.sourceDependencies,
      valueBindingIds: mapping.valueBindingIds,
    }));
  return 'artifact-v2:' + validationDigest(
    JSON.stringify({
      projectId: state.projectId,
      sourceAttributeGroups: state.sourceAttributeGroups,
      targetAttributeGroup: state.targetAttributeGroup,
      sourceQuerySql: state.sourceQuerySql,
      sourceQueryModifiers: state.sourceQueryModifiers,
      contextValues: state.validationValuesSignature,
      mappingSql: state.mappingSql,
      mappingPreviewSql: state.mappingPreviewSql,
      mappingSqlVariant: state.mappingSqlVariant,
      compiledMappingSql: state.compiledMappingSql,
      compiledMappingPreviewSql: state.compiledMappingPreviewSql,
      compiledMappingContextHash: state.compiledMappingContextHash,
      firmValues: state.firmValues,
      semanticContext: state.semanticContext,
      sources,
      target,
      drivingTableId: state.drivingTableId,
      derived,
      relationships: state.relationships,
      mappings,
      filter: state.sourceFilterSql ?? "",
      groupBy: state.sourceGroupBySql ?? "",
      orderBy: state.sourceOrderBySql ?? "",
    }),
  );
}

export function mappingValidationUsesProjectValues(state: ValidationSignatureInput): boolean {
  const mappings = state.mappings.filter(hasMappingDefinition);
  if (mappings.some(row => row.mappingMode === 'attribute' || row.valueBindingIds?.length)) return true;
  return referencedSqlProjectValues([
    state.sourceQuerySql, state.sourceFilterSql, state.sourceGroupBySql, state.sourceOrderBySql,
    state.mappingSql, state.mappingPreviewSql, state.compiledMappingSql, state.compiledMappingScriptSql,
    state.compiledMappingPreviewSql,
    ...Object.values(state.sourceQueryModifiers ?? {}).filter(value => typeof value === 'string'),
    ...state.derivedSources.filter(source => source.isSelected).flatMap(source => [source.sqlText, source.definitionSql]),
    ...state.relationships.map(join => join.sqlPredicate),
    ...mappings.flatMap(row => [row.expression, row.constantValue]),
  ].join('\n')).length > 0;
}

/** Durable identity of the validated mapping and the SQL that can be published. */
export function computeMappingValidationSignature(state: ValidationSignatureInput): string {
  const sources = resolveSelectedSourceTables(state);
  const selectedDerived = state.derivedSources.filter(source => source.isSelected);
  const relationId = (id: string | null | undefined) =>
    id?.startsWith('sql-instance:') ? id : sources.find(table => table.tableId === id)?.qualifiedName ?? id ?? null;
  const relationIds = new Set([...sources.map(table => table.tableId), ...selectedDerived.map(source => source.id)]);
  const relationships = state.relationships
    .filter(join => join.leftTableId && join.rightTableId && relationIds.has(join.leftTableId) && relationIds.has(join.rightTableId))
    .map(join => ({
      left: relationId(join.leftTableId),
      right: relationId(join.rightTableId),
      type: join.joinType ?? 'INNER',
      predicate: join.sqlPredicate || null,
      conditions: join.sqlPredicate ? [] : (join.conditions ?? [])
        .filter(term => term.leftColumn && term.rightColumn)
        .map((term, index) => ({
          left: term.leftColumn, right: term.rightColumn, operator: term.operator ?? '=',
          connector: index ? term.connector ?? 'AND' : null,
        })),
    }))
    .filter(join => join.predicate || join.conditions.length);
  return 'artifact-v3:' + validationDigest({
    projectId: state.projectId ?? null,
    sources: sources.map(table => [relationId(table.tableId), table.qualifiedName]).sort(),
    target: resolveSelectedTargetTable(state)?.qualifiedName ?? null,
    driver: relationId(state.drivingTableId),
    derived: selectedDerived.map(source => ({
      id: source.id, name: source.sourceName, sql: source.sqlText || null,
      definition: source.definitionSql || null, view: source.physicalViewName || null,
      scope: source.queryScope ?? {}, parents: source.parentDerivedSourceIds ?? source.derivedSourceIds ?? [],
    })).sort((left, right) => left.id.localeCompare(right.id)),
    relationships,
    sourceQuery: [state.sourceQuerySql, state.sourceFilterSql, state.sourceGroupBySql, state.sourceOrderBySql]
      .map(sql => sql ?? ''),
    sourceQueryModifiers: state.sourceQueryModifiers ?? {},
    mappings: state.mappings.filter(hasMappingDefinition).map(row => ({
      targetColumn: row.targetColumn, targetSqlName: row.targetSqlName || null, targetType: row.targetType,
      sourceColumns: row.sourceColumns ?? (row.sourceColumn ? [row.sourceColumn] : []),
      sourceDependencies: row.sourceDependencies ?? [], mode: row.mappingMode ?? 'source',
      constantValue: row.constantValue ?? null, attributeName: row.attributeName ?? null,
      expression: row.expression || null, rule: row.rule, nlRule: row.nlRule ?? null,
      valueBindingIds: row.valueBindingIds ?? [], selectedFirmValueNames: row.selectedFirmValueNames ?? [],
    })),
    sql: [state.mappingSql, state.mappingPreviewSql, state.compiledMappingSql, state.compiledMappingPreviewSql,
      state.compiledMappingScriptSql].map(sql => sql ?? ''),
    sqlVariant: state.mappingSqlVariant ?? null,
    compiledReady: state.compiledMappingReady ?? false,
    compiledContext: state.compiledMappingContextHash || null,
    values: mappingValidationUsesProjectValues(state) ? state.validationValuesSignature ?? null : null,
  });
}

export function currentMappingIsValidated(state: ValidationSignatureInput & {sqlValidatedSignature?: string | null}): boolean {
  const signature = state.sqlValidatedSignature;
  if (!signature || Object.keys(state.pendingManualEditSnapshots ?? {}).length) return false;
  return signature === (signature.startsWith('artifact-v2:')
    ? computeMappingValidationRequestSignature(state)
    : computeMappingValidationSignature(state));
}

export function readValidatedSignature(
  validationHistory: unknown,
): string | null {
  if (!Array.isArray(validationHistory)) return null;
  for (let index = validationHistory.length - 1; index >= 0; index -= 1) {
    const entry = validationHistory[index] as Record<string, unknown> | null;
    if (entry && entry.kind === MAPPING_SQL_VALIDATION_KIND && entry.valid !== false && typeof entry.signature === "string") {
      return entry.signature;
    }
  }
  return null;
}
