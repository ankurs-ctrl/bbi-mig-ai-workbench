import { selectionValidationSignature, sourcePreparationSignature, readSourceValidation, firmValuesSignature, type SourceValidation } from "../shared/validation-context";
import { rowMappingStatus, rowValidationIsCurrent, validatedRow, completeMappingDefinition, hasMappingDefinition } from "../shared/row-validation-state";
import { definitionKey, previousMappingCandidate, currentValidationCandidate, reviewCatalog, concreteCandidate } from "@/features/sttm/mapping/mapping-review-model";
import { mappingReviewSummary } from "@/features/sttm/mapping/mapping-review-summary";
import { rankedRowCandidates, candidateRowUpdates, candidateConfidence, candidatePolicyCompatible, refreshCandidateValidation, type CandidateValidationFailure, aiUndoSnapshot } from "@/features/sttm/mapping/sheet-candidates";
import type { AutoMapCandidate, AutoMapSuggestion } from "@/types/api-contract";
import { sqlTableReference } from '@/features/sttm/shared/sql-identifiers';
import { sqlIdentifierKey, sqlIdentifierParts, sqlIdentifierSuffixMatches } from '@/features/sttm/shared/sql-identifiers';
import { sha256 } from "@noble/hashes/sha256";
import { createSlice, createAsyncThunk, createAction, type PayloadAction } from "@reduxjs/toolkit";
import { getApiErrorMessage } from "@/api/axiosInstance";
import { reportMappingOpenFailure } from "@/features/mappings/open-mapping-errors";
import { conversationService } from "@/services/conversationService";
import { recommendationService } from "@/services/recommendationService";
import { dbService } from "@/services/dbService";
import { restoreImportedPhysicalInstances } from "@/features/sttm/shared/imported-physical-instances";
import { workbenchService, type TableRef } from "@/services/workbenchService";
import {
  preparedContextService, type PreparedWorkspaceContext,
} from "@/services/preparedContextService";
import { authService } from "@/services/authService";
import { getSttmBuilderAssistantPage } from "@/features/sttm/shared/sttm-builder-routes";
import { isDerivedSourceGenerationText } from "@/features/sttm/shared/derived-source-intent";
import { isValuePlaceholder } from "@/features/sttm/mapping/project-attribute-utils";
import { readValidatedSignature } from "@/features/sttm/shared/mapping-validation";
import { workspaceDerivedSources } from "@/features/sttm/shared/derived-source-closure";
import { joinConnectorPayload } from "@/features/sttm/source-target/join-predicate";
import {
  getSttm,
  listProjectAttributes,
  type ProjectAttributeRecord,
} from "@/services/projectService";
import type {
  AssistantInferenceRecord,
  AssistantPreferenceState,
  AssistantSignal,
  AssistantSignalStatus,
  AutoMappingReview,
  ConversationEnvelopeResponse,
  MappingIntent,
  RelationGraphContext,
  SemanticLevel,
  SemanticContextItem,
  SourceMappingResult,
  STTMBuilderEnvelopeResponse,
  TransformationResult,
  FIRRecommendation,
} from "@/types/api-contract";
import type { UserSession } from "@/types/user";
import type {
  BuilderErrorState,
  BuilderLoadState,
  ChatMessage,
  Column,
  ColumnGroup,
  DatabaseNode,
  DerivedSource,
  JoinConfig,
  MappingRuleType,
  MappingStatus,
  MappingSuggestion,
  PendingDerivedSourceDraft,
  RuleCondition,
  RuleGroup,
  SourceTargetInfo,
  TableNode,
  MappingState,
  MappingWorkspaceSnapshot,
  PendingAiMappingReview,
  ParsedSqlWorkspaceApplyPayload,
} from "@/features/sttm/types/sttm.types";
import {
  resolveSelectedSourceTables,
  resolveSelectedTargetTable,
} from "@/features/sttm/shared/sttm-selection-utils";
import { selectedDerivedRelations } from "@/features/sttm/shared/derived-source-closure";
import { hydrateDerivedColumns } from "@/features/sttm/shared/derived-source-columns";
import {
  buildWorkbenchContextSnapshot,
  relationshipItems,
  type WorkbenchCheckpoint,
} from "@/features/sttm/context/workbench-context";
import {
  buildLegacyAliasRewrites,
  readablePreviewSql,
  relationAliasFor,
  rewriteLegacyAliasReference,
} from "@/features/sttm/mapping/relation-alias";
import {
  authoredSqlIsCurrent,
  computeAuthoredSqlSemanticKey,
} from "@/features/sttm/mapping/authored-sql-key";
import { normalizeCompilerContextHash, savedCompilerSemanticContext } from "@/features/sttm/mapping/mapping-sql-artifact";
import { buildCteDraft, buildFallbackSourceQuerySql, buildWorkingMappingSql, derivedDefinitionSql, derivedSqlAlias } from "@/features/sttm/mapping/mapping-utils";
import { bindImportedExpression, missingTargetMappings, reconcileUploadedTargets, savedMappingEvidence } from "@/features/sttm/shared/mapping-row-recovery";

export {
  collectSelectedSourceQualifiedNames,
  getSelectedSourceTables,
  getSelectedTargetTable,
} from "@/features/sttm/shared/sttm-selection-utils";

// ─── helpers ───────────────────────────────────────────────────────
function getErrorMessage(error: unknown, fallback: string): string {
  return getApiErrorMessage(error, fallback);
}

function isSemanticRelationshipCompatibilityError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const payload = (error as { payload?: { code?: string; message?: string } }).payload;
  return (
    payload?.code === "SEMANTIC_RELATIONSHIP_INVALID" ||
    String(payload?.message ?? "").includes("cannot be represented safely in Cortex Analyst")
  );
}

function makeTableRef(qualifiedName: string): TableRef {
  const ref = sqlTableReference(qualifiedName);
  if (!ref) throw new Error('Expected a fully qualified physical table identifier');
  return ref;
}

/** TableRef only for complete DATABASE.SCHEMA.TABLE names; derived ids and partial names yield null. */
function qualifiedTableRefOrNull(qualifiedName: string | null | undefined): TableRef | null {
  const parts = String(qualifiedName ?? "")
    .split(".")
    .map((part) => part.trim().replace(/^"|"$/g, ""))
    .filter(Boolean);
  if (parts.length !== 3 || String(qualifiedName).startsWith("sql-cte:")) return null;
  return { database: parts[0], schema: parts[1], table: parts[2] };
}

function authoredSqlKeyFromState(state: SttmBuilderState): string {
  return computeAuthoredSqlSemanticKey({
    sources: state.sources,
    targets: state.targets,
    derivedSources: state.derivedSources,
    relationships: state.relationships,
    mappings: state.mappings,
    drivingTableId: state.drivingTableId,
    sourceFilterSql: state.sourceFilterSql,
    sourceGroupBySql: state.sourceGroupBySql,
    sourceOrderBySql: state.sourceOrderBySql,
    sourceQueryModifiers: state.sourceQueryModifiers,
  });
}

/** Display-only baseline. Never an execution/validation proof. */
export function compiledSqlDisplayKey(state: SttmBuilderState): string {
  return JSON.stringify([state.activeProjectId, state.activeSttmId, state.sourceQuerySql, authoredSqlKeyFromState(state)]);
}
export function selectRetainedCompiledSql(state: SttmBuilderState): string | null {
  return state.compiledMappingDisplayKey === compiledSqlDisplayKey(state)
    ? state.compiledMappingScriptSql || state.compiledMappingPreviewSql || null : null;
}

/** Authored SQL is authoritative only while the workspace still matches its key. */
export function selectAuthoredSqlIsCurrent(state: SttmBuilderState): boolean {
  return authoredSqlIsCurrent(state.mappingSql, state.authoredSqlSemanticKey, {
    sources: state.sources,
    targets: state.targets,
    derivedSources: state.derivedSources,
    relationships: state.relationships,
    mappings: state.mappings,
    drivingTableId: state.drivingTableId,
    sourceFilterSql: state.sourceFilterSql,
    sourceGroupBySql: state.sourceGroupBySql,
    sourceOrderBySql: state.sourceOrderBySql,
    sourceQueryModifiers: state.sourceQueryModifiers,
  });
}

/** For assistant context only. Live workspace SQL carries no validation authority. */
export function selectAssistantMappingSql(state: SttmBuilderState) {
  if (selectAuthoredSqlIsCurrent(state)) {
    return { mappingSql: state.mappingSql, mappingPreviewSql: state.mappingPreviewSql };
  }
  const compiled = selectRetainedCompiledSql(state);
  if (compiled && state.compiledMappingReady) {
    return { mappingSql: compiled, mappingPreviewSql: state.compiledMappingPreviewSql };
  }
  const sourceTables = resolveSelectedSourceTables(state);
  const baseSql = buildFallbackSourceQuerySql({
    sourceQuerySql: state.sourceQuerySql,
    sourceTables: sourceTables.map(table => makeTableRef(table.qualifiedName)),
    derivedSources: state.derivedSources.filter(source => source.isSelected),
    relationships: relationshipItems(state.relationships),
    drivingTable: qualifiedTableRefOrNull(state.drivingTableId),
  });
  const graph = buildRelationGraph(sourceTables, state.derivedSources, state.relationships,
    state.mappings, [], state.sourceQueryModifiers);
  const hasMappings = state.mappings.some(hasMappingDefinition);
  const cte = hasMappings && buildCteDraft({
    graph, drivingId: state.drivingTableId, mappings: state.mappings,
    filterSql: state.sourceFilterSql, groupBySql: state.sourceGroupBySql, orderBySql: state.sourceOrderBySql,
  });
  const sql = cte && cte.status !== 'blocked' ? cte.sql : buildWorkingMappingSql({
    mappings: state.mappings, sourceQuerySql: baseSql, sourceQueryModifiers: state.sourceQueryModifiers,
    sourceFilterSql: state.sourceFilterSql, sourceGroupBySql: state.sourceGroupBySql, sourceOrderBySql: state.sourceOrderBySql,
  });
  const mappingSql = readablePreviewSql(sql, graph.nodes.map(node => ({
    identity: node.relation_id,
    alias: node.alias,
    displaySeed: node.table?.table ?? state.derivedSources.find(source => source.id === node.relation_id)?.sourceName,
  })));
  return { mappingSql: hasMappings ? mappingSql : null, mappingPreviewSql: (hasMappings || baseSql) ? mappingSql : null };
}

function snapshotTableFqn(value: unknown): string | null {
  if (typeof value === "string") return value || null;
  if (!value || typeof value !== "object") return null;
  const ref = value as Record<string, unknown>;
  const direct = ref.qualified_name ?? ref.qualifiedName ?? ref.fqn;
  if (typeof direct === "string" && direct) return direct;
  const parts = [ref.database, ref.schema, ref.table].map((part) => String(part ?? ""));
  return parts.every(Boolean) ? parts.join(".") : null;
}

function normalizeSnapshotRelationships(
  value: unknown,
  relationLabels: Map<string, string> = new Map(),
): JoinConfig[] {
  if (!Array.isArray(value)) return [];
  return deduplicateRelationships(value.flatMap((raw, index) => {
    if (!raw || typeof raw !== "object") return [];
    const item = raw as Record<string, unknown>;
    const rawLeft = item.left_table ?? item.leftTableId ?? item.left_relation_id;
    const rawRight = item.right_table ?? item.rightTableId ?? item.right_relation_id;
    const leftKey = typeof rawLeft === "string" ? rawLeft : "";
    const rightKey = typeof rawRight === "string" ? rawRight : "";
    const leftTableId = relationLabels.get(leftKey) ?? snapshotTableFqn(rawLeft);
    const rightTableId = relationLabels.get(rightKey) ?? snapshotTableFqn(rawRight);
    if (!leftTableId || !rightTableId) return [];
    const conditions = Array.isArray(item.conditions)
      ? item.conditions.flatMap((rawCondition) => {
          if (!rawCondition || typeof rawCondition !== "object") return [];
          const condition = rawCondition as Record<string, unknown>;
          const leftColumn = String(condition.left_column ?? condition.leftColumn ?? "");
          const rightColumn = String(condition.right_column ?? condition.rightColumn ?? "");
          if (!leftColumn || !rightColumn) return [];
          const connector = String(condition.connector ?? "").trim().toUpperCase();
          return [{
            leftColumn,
            rightColumn,
            operator: String(condition.operator ?? "="),
            ...(connector === "AND" || connector === "OR" ? { connector: connector as "AND" | "OR" } : {}),
          }];
        })
      : [];
    const sqlPredicate = String(item.sqlPredicate ?? item.sql_predicate ?? item.additional_predicate ?? "") || undefined;
    if (!conditions.length && !sqlPredicate) return [];
    const rawJoinType = String(item.join_type ?? item.joinType ?? "INNER").toUpperCase();
    const joinType = (["INNER", "LEFT", "RIGHT", "FULL"].includes(rawJoinType)
      ? rawJoinType
      : "INNER") as JoinConfig["joinType"];
    return [{
      id: String(item.id ?? item.edge_id ?? item.constraint_name ?? item.constraintName ?? `snapshot_join_${index}`),
      leftTableId,
      rightTableId,
      joinType,
      constraintName: String(item.constraint_name ?? item.constraintName ?? "") || undefined,
      leftRelationOverride: String(item.left_relation_override ?? item.leftRelationOverride ?? "") || undefined,
      rightRelationOverride: String(item.right_relation_override ?? item.rightRelationOverride ?? "") || undefined,
      source: String(item.source ?? "USER_DEFINED").toUpperCase() === "FOREIGN_KEY"
        ? "FOREIGN_KEY"
        : "USER_DEFINED",
      locked: Boolean(item.locked ?? false),
      conditions,
      sqlPredicate,
    }];
  }));
}

function normalizedRelationshipSignature(relationship: JoinConfig): string {
  if (relationship.sqlPredicate) return JSON.stringify([
    relationship.leftTableId, relationship.rightTableId, relationship.joinType ?? "INNER", relationship.sqlPredicate,
    relationship.leftRelationOverride ?? null, relationship.rightRelationOverride ?? null,
  ]);
  const leftTable = String(relationship.leftTableId ?? "").trim().toUpperCase();
  const rightTable = String(relationship.rightTableId ?? "").trim().toUpperCase();
  const reverse = leftTable.localeCompare(rightTable) > 0;
  const firstTable = reverse ? rightTable : leftTable;
  const secondTable = reverse ? leftTable : rightTable;
  const rawJoinType = String(relationship.joinType ?? "INNER").trim().toUpperCase();
  const joinType = reverse
    ? rawJoinType === "LEFT"
      ? "RIGHT"
      : rawJoinType === "RIGHT"
        ? "LEFT"
        : rawJoinType
    : rawJoinType;
  const renderedConditions = (relationship.conditions ?? [])
    .map((condition, index) => {
      const leftColumn = String(condition.leftColumn ?? "").trim().toUpperCase();
      const rightColumn = String(condition.rightColumn ?? "").trim().toUpperCase();
      const firstColumn = reverse ? rightColumn : leftColumn;
      const secondColumn = reverse ? leftColumn : rightColumn;
      const operator = String(condition.operator ?? "=").trim().toUpperCase();
      const text = `${firstTable}.${firstColumn}${operator}${secondTable}.${secondColumn}`;
      return index > 0 && String(condition.connector ?? "").trim().toUpperCase() === "OR" ? `${text}|OR` : text;
    });
  const conditions = (renderedConditions.some((item) => item.endsWith("|OR"))
    ? renderedConditions
    : [...renderedConditions].sort()
  ).join("&");
  const overrides = reverse
    ? [relationship.rightRelationOverride, relationship.leftRelationOverride]
    : [relationship.leftRelationOverride, relationship.rightRelationOverride];
  return `${firstTable}|${secondTable}|${joinType}|${conditions}|${JSON.stringify(overrides)}`;
}

export function deduplicateRelationships(relationships: JoinConfig[]): JoinConfig[] {
  const unique = new Map<string, JoinConfig>();
  for (const relationship of relationships) {
    const key = normalizedRelationshipSignature(relationship);
    const current = unique.get(key);
    if (!current || (relationship.source === "USER_DEFINED" && current.source !== "USER_DEFINED")) {
      unique.set(key, relationship);
    }
  }
  return [...unique.values()];
}

function cloneBranch(branch: DatabaseNode[]): DatabaseNode[] {
  return branch.map((db) => ({
    ...db,
    schemas: db.schemas.map((s) => ({
      ...s,
      tables: s.tables.map((t) => ({ ...t })),
    })),
  }));
}

function mergeColumnsIntoTables(
  tables: TableNode[],
  groups: ColumnGroup[]
): TableNode[] {
  return tables.map((table) => {
    const group = groups.find((item) => item.qualifiedName === table.qualifiedName);
    if (!group) return table;
    return {
      ...table,
      columns: group.columns.length,
      columnItems: group.columns,
    };
  });
}

function mergeColumnsIntoBranch(
  branch: DatabaseNode[],
  groups: ColumnGroup[]
): DatabaseNode[] {
  for (const db of branch) {
    for (const schema of db.schemas) {
      schema.tables = mergeColumnsIntoTables(schema.tables, groups);
    }
  }
  return branch;
}

function buildSelectedColumnsByTable(
  groups: ColumnGroup[]
): Record<string, string[]> | null {
  if (!groups.length) return null;

  const out: Record<string, string[]> = {};
  for (const group of groups) {
    const selected = group.columns
      .filter((column) => !!column.name)
      .map((column) => column.name as string);
    if (selected.length) {
      out[group.qualifiedName] = selected;
    }
  }
  return Object.keys(out).length ? out : null;
}

function buildRelationshipPayload(joins: JoinConfig[]) {
  return joins
    .filter(
      (join) =>
        !!join.leftTableId &&
        !!join.rightTableId &&
        (!!join.conditions?.length || !!join.sqlPredicate)
    )
    .flatMap((join) => {
      const leftParts = String(join.leftTableId).split(".", 3);
      const rightParts = String(join.rightTableId).split(".", 3);
      // Derived-source IDs are valid relation-graph nodes but are not physical
      // TableRef values. Their joins stay in relation_graph and must not be
      // copied into this legacy physical-table compatibility field.
      if (
        leftParts.length !== 3 ||
        rightParts.length !== 3 ||
        leftParts.some((part) => !part) ||
        rightParts.some((part) => !part)
      ) {
        return [];
      }
      return [{
        left_table: makeTableRef(join.leftTableId as string),
        right_table: makeTableRef(join.rightTableId as string),
        constraint_name: join.constraintName ?? null,
        ...(join.leftRelationOverride ? { left_relation_override: join.leftRelationOverride } : {}),
        ...(join.rightRelationOverride ? { right_relation_override: join.rightRelationOverride } : {}),
        join_type: join.joinType ?? "INNER",
        sql_predicate: join.sqlPredicate ?? null,
        source: join.source ?? "USER_DEFINED",
        locked: join.locked ?? false,
        conditions: (join.conditions ?? [])
          .filter((condition) => !!condition.leftColumn && !!condition.rightColumn)
          .map((condition) => ({
            left_column: condition.leftColumn as string,
            right_column: condition.rightColumn as string,
            operator: condition.operator ?? "=",
            ...joinConnectorPayload(condition.connector),
          })),
      }];
    })
    .filter((join) => join.conditions.length > 0 || join.sql_predicate);
}

function getSelectedDerivedSourceIds(derivedSources: DerivedSource[]): string[] {
  return derivedSources.filter((source) => source.isSelected).map((source) => source.id);
}

function buildRelationGraph(
  sourceTables: ReturnType<typeof resolveSelectedSourceTables>,
  derivedSources: DerivedSource[],
  joins: JoinConfig[],
  mappings: MappingState[],
  projectAttributes: ProjectAttributeRecord[] = [],
  queryModifiers: Record<string, string> = {},
): RelationGraphContext {
  const selectedDerived = selectedDerivedRelations(derivedSources);
  const nodes: RelationGraphContext["nodes"] = [
    ...sourceTables.map((table) => ({
      relation_id: table.tableId.startsWith("sql-instance:") ? table.tableId : table.qualifiedName,
      kind: "PHYSICAL_TABLE" as const,
      alias: relationAliasFor(table.tableId.startsWith("sql-instance:") ? table.tableId : table.qualifiedName),
      table: makeTableRef(table.qualifiedName),
      output_columns: table.columnItems?.map((column) => ({
        name: column.name,
        data_type: column.type,
        is_primary_key: column.isPrimaryKey,
      })) ?? [],
    })),
    ...selectedDerived.map((source) => ({
      relation_id: source.id,
      kind: "DERIVED_SOURCE" as const,
      alias: derivedSqlAlias(source),
      derived_source_id: source.id,
      ...(source.definitionSourceId ? { definition_relation_id: source.definitionSourceId } : {}),
      physical_view_name: source.physicalViewName ?? null,
      sql_text: derivedDefinitionSql(source) || null,
      definition_sql: source.definitionSql ?? null,
      query_scope: source.queryScope ?? null,
      original_cte_name: String(source.queryScope?.name_sql ?? source.queryScope?.name ?? source.sourceName),
      output_columns: source.outputColumns ?? source.previewColumns?.map((column) => ({
        name: column.name,
        data_type: column.dataType,
        is_primary_key: column.isPrimaryKey,
      })) ?? [],
      column_semantics: source.columnSemantics ?? [],
      grain: source.grain ?? null,
      keys: source.keys ?? [],
      dependency_hash: source.sourceDependencyHash ?? source.upstreamHash ?? null,
      parent_relation_ids: source.parentDerivedSourceIds ?? source.derivedSourceIds ?? [],
      base_relation_ids: (source.baseSourceTables ?? []).map((table) =>
        `${table.database}.${table.schema}.${table.table}`.replace(/\.+/g, "."),
      ),
    })),
  ];
  const nodeIds = new Set(nodes.map((node) => node.relation_id));
  const edges = joins
    .filter(
      (join) =>
        !!join.leftTableId &&
        !!join.rightTableId &&
        nodeIds.has(join.leftTableId) &&
        nodeIds.has(join.rightTableId) &&
        (!!join.conditions?.length || !!join.sqlPredicate),
    )
    .map((join, index) => ({
      edge_id: join.id ?? `relation-edge-${index + 1}`,
      left_relation_id: join.leftTableId as string,
      right_relation_id: join.rightTableId as string,
      ...(join.leftRelationOverride ? { left_relation_override: join.leftRelationOverride } : {}),
      ...(join.rightRelationOverride ? { right_relation_override: join.rightRelationOverride } : {}),
      join_type: join.joinType ?? "INNER",
      provenance: join.source ?? "USER_DEFINED",
      validation_status: join.locked ? "validated" : "selected",
      additional_predicate: join.sqlPredicate ?? null,
      conditions: (join.sqlPredicate ? [] : join.conditions ?? [])
        .filter((condition) => condition.leftColumn && condition.rightColumn)
        .map((condition) => ({
          left_column: condition.leftColumn as string,
          right_column: condition.rightColumn as string,
          operator: condition.operator ?? "=",
          ...joinConnectorPayload(condition.connector),
        })),
    }))
    .filter((edge) => edge.conditions.length > 0 || edge.additional_predicate);
  const mappingValueBindings = mappings
    .filter(
      (mapping) =>
        (mapping.mappingMode === "constant" || mapping.mappingMode === "attribute")
        && mapping.constantValue != null,
    )
    .map((mapping) => {
      const projectAttribute = mapping.mappingMode === "attribute"
        ? projectAttributes.find(
            (attribute) => attribute.attribute_name.toUpperCase() === String(mapping.attributeName ?? "").toUpperCase(),
          )
        : undefined;
      const placeholder = projectAttribute
        ? `$${projectAttribute.attribute_name}`
        : String(mapping.constantValue);
      return {
        binding_id: `value:${mapping.id}`,
        value: placeholder,
        resolved_value: projectAttribute?.attribute_value,
        data_type: projectAttribute?.attribute_type || mapping.targetType || null,
        is_placeholder: placeholder.trim().startsWith("$"),
        allow_project_specific_value: mapping.mappingMode === "attribute",
        resolution_status: projectAttribute
          ? "project_attribute"
          : placeholder.trim().startsWith("$")
            ? "placeholder_contract"
            : "resolved",
        attribute_name: mapping.mappingMode === "attribute" ? mapping.attributeName ?? null : null,
      };
    });
  const existingBindingNames = new Set(
    mappingValueBindings
      .map((binding) => String(binding.attribute_name ?? "").toUpperCase())
      .filter(Boolean),
  );
  const projectValueBindings = projectAttributes
    .filter((attribute) => !existingBindingNames.has(attribute.attribute_name.toUpperCase()))
    .map((attribute) => ({
      binding_id: `project-attribute:${attribute.attribute_id}`,
      value: `$${attribute.attribute_name}`,
      resolved_value: attribute.attribute_value,
      data_type: attribute.attribute_type || null,
      is_placeholder: true,
      allow_project_specific_value: true,
      resolution_status: "project_attribute",
      attribute_name: attribute.attribute_name,
    }));
  const value_bindings = [...mappingValueBindings, ...projectValueBindings];
  return { nodes, edges, value_bindings, query_modifiers: queryModifiers };
}

function findTargetDescription(
  semanticItems: SemanticContextItem[] | null | undefined,
  targetFqn: string | null,
  targetColumn: string,
): string | null {
  if (!targetFqn) return null;
  const item = semanticItems?.find((candidate) => {
    const table = candidate.table;
    return `${table.database}.${table.schema}.${table.table}`.toUpperCase() === targetFqn.toUpperCase();
  });
  const model = item?.semantic_model;
  if (!model || typeof model !== "object") return null;
  const attributes = (model as { attributes?: unknown }).attributes;
  if (!Array.isArray(attributes)) return null;
  const attribute = attributes.find(
    (candidate) =>
      candidate &&
      typeof candidate === "object" &&
      String((candidate as Record<string, unknown>).name ?? "").toUpperCase() === targetColumn.toUpperCase(),
  ) as Record<string, unknown> | undefined;
  const description = attribute?.business_meaning ?? attribute?.summary ?? attribute?.description;
  return typeof description === "string" && description.trim() ? description.trim() : null;
}

type SemanticRefreshResult = Awaited<ReturnType<typeof dbService.refreshSemanticContext>>;

function getCurrentAssistantPage() {
  if (typeof window === "undefined") {
    return "builder" as const;
  }
  return getSttmBuilderAssistantPage(window.location.pathname);
}

function getCurrentAssistantSurface(page: "builder" | "mapping" | "summary", isDerivedSourcePrompt: boolean) {
  if (page === "mapping") return "MAPPING" as const;
  if (isDerivedSourcePrompt) return "DERIVED_SOURCE" as const;
  return "SOURCE_SELECTION" as const;
}

function createChatMessageId() {
  return `chat_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

type AssistantEnvelopeResponse = STTMBuilderEnvelopeResponse | ConversationEnvelopeResponse;

function isConversationEnvelopeResponse(
  response: AssistantEnvelopeResponse | Record<string, unknown> | null | undefined,
): response is ConversationEnvelopeResponse {
  return Boolean(
    response &&
      typeof response === "object" &&
      "operation" in response &&
      typeof response.operation === "string" &&
      response.operation.startsWith("conversation."),
  );
}

function extractClarificationOptions(response: {
  data?: { artifact?: Record<string, unknown> | null; status?: string | null } | null;
}) {
  const artifact = resolveAgentResponseParts(
    response as STTMBuilderEnvelopeResponse,
  ).artifact;
  if (!artifact || typeof artifact !== "object") return [];
  const direct = artifact.clarification_options;
  if (Array.isArray(direct)) {
    return direct.map((item) => String(item)).filter(Boolean);
  }
  const suggestions = artifact.suggestions;
  if (Array.isArray(suggestions)) {
    return suggestions.map((item) => String(item)).filter(Boolean);
  }
  return [];
}

type EmbeddedAgentEnvelope = Partial<STTMBuilderEnvelopeResponse> & {
  data?: {
    agent?: string | null;
    result?: Record<string, unknown> | null;
    message?: string | null;
    artifact_type?: string | null;
    artifact?: Record<string, unknown> | null;
  } | null;
  warnings?: unknown[] | null;
};

type ResolvedAgentResponseParts = {
  agent: string | null;
  artifact: Record<string, unknown> | null;
  artifactType: string | null;
  message: string;
  result: SourceMappingResult | TransformationResult | null;
  warnings: string[];
};

function extractJsonObjectCandidate(text: string) {
  const start = text.indexOf("{");
  const end = text.lastIndexOf("}");
  if (start !== -1 && end > start) {
    return text.slice(start, end + 1);
  }
  return text.trim();
}

function parseEmbeddedAgentEnvelope(text: string | null | undefined): EmbeddedAgentEnvelope | null {
  if (typeof text !== "string") return null;

  const trimmed = text.trim();
  if (!trimmed) return null;

  const candidates = [
    ...Array.from(trimmed.matchAll(/```(?:json)?\s*([\s\S]*?)```/gi), (match) => match[1]?.trim() ?? ""),
    trimmed.startsWith("{") && trimmed.endsWith("}") ? trimmed : "",
    trimmed.includes('"contract_version"') || trimmed.includes('"operation"') || trimmed.includes('"data"')
      ? extractJsonObjectCandidate(trimmed)
      : "",
  ].filter(Boolean);

  for (const candidate of candidates) {
    try {
      const parsed = JSON.parse(extractJsonObjectCandidate(candidate));
      if (
        parsed &&
        typeof parsed === "object" &&
        (
          "data" in parsed ||
          "operation" in parsed ||
          "contract_version" in parsed
        )
      ) {
        return parsed as EmbeddedAgentEnvelope;
      }
    } catch {
      continue;
    }
  }

  return null;
}

function looksLikeEmbeddedAgentEnvelope(text: string | null | undefined) {
  return parseEmbeddedAgentEnvelope(text) !== null;
}

function extractWarningMessages(warnings: unknown[] | null | undefined) {
  if (!Array.isArray(warnings)) return [];
  return warnings
    .map((warning) => {
      if (typeof warning === "string") {
        return warning.trim();
      }
      if (warning && typeof warning === "object") {
        const message =
          ("message" in warning && typeof warning.message === "string" && warning.message) ||
          ("detail" in warning && typeof warning.detail === "string" && warning.detail) ||
          "";
        return message.trim();
      }
      return "";
    })
    .filter(Boolean);
}

function resolveAgentResponseParts(
  response: STTMBuilderEnvelopeResponse,
): ResolvedAgentResponseParts {
  const embedded =
    parseEmbeddedAgentEnvelope(response.data?.message) ??
    parseEmbeddedAgentEnvelope(response.message);
  const artifact =
    (response.data?.artifact && typeof response.data.artifact === "object"
      ? (response.data.artifact as Record<string, unknown>)
      : null) ??
    (embedded?.data?.artifact && typeof embedded.data.artifact === "object"
      ? embedded.data.artifact
      : null);
  const plainDataMessage =
    typeof response.data?.message === "string" && !looksLikeEmbeddedAgentEnvelope(response.data.message)
      ? response.data.message.trim()
      : "";
  const plainRootMessage =
    typeof response.message === "string" && !looksLikeEmbeddedAgentEnvelope(response.message)
      ? response.message.trim()
      : "";
  const embeddedMessage =
    typeof embedded?.data?.message === "string" ? embedded.data.message.trim() : "";

  return {
    agent:
      response.data?.agent ??
      response.agent ??
      (typeof embedded?.data?.agent === "string" ? embedded.data.agent : null) ??
      (typeof embedded?.agent === "string" ? embedded.agent : null) ??
      null,
    artifact,
    artifactType:
      response.data?.artifact_type ??
      (typeof embedded?.data?.artifact_type === "string" ? embedded.data.artifact_type : null) ??
      null,
    message: plainDataMessage || embeddedMessage || plainRootMessage,
    result:
      (response.data?.result as SourceMappingResult | TransformationResult | null | undefined) ??
      (response.result as SourceMappingResult | TransformationResult | null | undefined) ??
      (embedded?.data?.result && typeof embedded.data.result === "object"
        ? (embedded.data.result as SourceMappingResult | TransformationResult)
        : null) ??
      (embedded?.result && typeof embedded.result === "object"
        ? (embedded.result as SourceMappingResult | TransformationResult)
        : null) ??
      null,
    warnings: [
      ...extractWarningMessages(response.warnings),
      ...extractWarningMessages(embedded?.warnings),
    ],
  };
}

function normalizeTargetKey(value: string) {
  // Same Snowflake resolution rule as the backend's canonical target binding.
  // Preserve quoted case and quoted dots; display names are never rewritten.
  const text = value.trim();
  // A bare column name such as `Import Notes` is not SQL: it names a quoted column.
  if (text && !/[".]/.test(text) && !/^[A-Za-z_][A-Za-z0-9_$]*$/.test(text)) return `"${text}"`;
  const parts: string[] = [];
  let offset = 0;
  while (offset < text.length) {
    const match = /^\s*("(?:""|[^"])+"|[A-Za-z_][A-Za-z0-9_$]*)\s*/.exec(text.slice(offset));
    if (!match) return `!invalid:${text}`;
    const token = match[1];
    const name = token.startsWith('"') ? token.slice(1, -1).replaceAll('""', '"') : token.toUpperCase();
    parts.push(/^[A-Z_][A-Z0-9_$]*$/.test(name) ? name : `"${name.replaceAll('"', '""')}"`);
    offset += match[0].length;
    if (offset === text.length) break;
    if (text[offset] !== '.' || ++offset === text.length) return `!invalid:${text}`;
  }
  return parts.join('.');
}

function targetKeyVariants(value: string) {
  const normalized = normalizeTargetKey(value);
  const leaf = /("(?:""|[^"])+"|[A-Z_][A-Z0-9_$]*)$/.exec(normalized)?.[0];
  return new Set([normalized, leaf ?? normalized]);
}

function isTransformationPrompt(text: string) {
  return [
    "preprocess",
    "pre-process",
    "pre processing",
    "preprocessing",
    "transform",
    "transformation",
    "rule",
    "sql fragment",
  ].some((token) => text.includes(token));
}

function isMappingMutationPrompt(text: string) {
  return /\b(apply|change|correct|fix|map|remap|set|update|use)\b/i.test(text);
}

function normalizeMentionToken(value: string) {
  return value.toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function resolveChatTargetMappings(
  state: SttmBuilderState,
  currentMessage: string,
): MappingState[] {
  const selected = state.mappings.filter((mapping) => state.selectedMappingIds.includes(mapping.id));
  if (selected.length) return selected;
  const active = state.mappings.find((mapping) => mapping.id === state.activeMappingId);
  if (active) return [active];

  const utterances = [
    ...state.chatMessages
      .filter((message) => message.role === "user" && message.content.trim())
      .map((message) => message.content),
    currentMessage,
  ].reverse();
  for (const utterance of utterances) {
    const normalizedUtterance = normalizeMentionToken(utterance);
    const matches = state.mappings.filter((mapping) => {
      const target = normalizeMentionToken(mapping.targetColumn);
      return target.length >= 3 && normalizedUtterance.includes(target);
    });
    if (matches.length === 1) return matches;
  }
  return [];
}

function parseRequestedConstantValue(text: string): string | null {
  if (!/\b(constant|literal|value)\b/i.test(text)) return null;
  const patterns = [
    /\b(?:constant|literal)\s+(?:value\s+)?(?:of\s+|to\s+|=\s*|:\s*|-\s*)?[`'"]?([^\s,;`'"]+)/i,
    /\bvalue\s*(?:of\s+|to\s+|=\s*|:\s*|-\s*)[`'"]?([^\s,;`'"]+)/i,
  ];
  for (const pattern of patterns) {
    const value = text.match(pattern)?.[1]?.trim();
    if (value && !["for", "all", "the", "this"].includes(value.toLowerCase())) return value;
  }
  return null;
}

function buildConstantMappingProposal(
  state: SttmBuilderState,
  mapping: MappingState,
  value: string,
): STTMBuilderEnvelopeResponse {
  const target = mapping.targetColumn;
  const result: SourceMappingResult = {
    mappings: {
      [target]: {
        source_attributes: [],
        source_dependencies: [],
        value_binding_ids: [],
        mapping_mode: "constant",
        constant_value: value,
        transformation_classification: "value",
        precedent_decision: "unresolved",
        precedent_mapping_id: null,
        confidence_score: 1,
        confidence_reason: `The user explicitly requested constant value ${value} for ${target}.`,
        preprocessing_rule: null,
        preprocessing_rule_type: "Value",
        preprocessing_nl_rule: `Set ${target} to constant value ${value} for every output row.`,
      },
    },
  };
  return {
    contract_version: "1.0",
    request_id: `local-constant-${Date.now()}`,
    operation: "sttm.transform",
    actor: null,
    context: { trace_id: `local-constant-${Date.now()}` },
    data: {
      intent: "TRANSFORM",
      status: "completed",
      agent: "TRANSFORMATION_AGENT",
      result,
      message: `Prepared a constant Value mapping for ${target}. Review it and choose Apply Changes to update the mapping row.`,
      artifact_type: "source_mapping",
      artifact: null,
    },
    warnings: [],
    error: null,
    meta: { deterministic_user_instruction: true },
    thread_id: state.agentThreadId ?? `local-workspace-${state.activeSttmId ?? "new"}`,
    parent_message_id: null,
    agent: "TRANSFORMATION_AGENT",
    result,
    message: `Prepared a constant Value mapping for ${target}. Review it and choose Apply Changes to update the mapping row.`,
  } as unknown as STTMBuilderEnvelopeResponse;
}

function getStructuredAgentResult(response: STTMBuilderEnvelopeResponse) {
  return resolveAgentResponseParts(response).result;
}

function extractNarrativeReviewFields(response: STTMBuilderEnvelopeResponse) {
  const text = resolveAgentResponseParts(response).message.trim();
  if (!text) {
    return null;
  }

  const codeBlockMatch = text.match(/```(?:sql)?\s*([\s\S]*?)```/i);
  const generatedRuleMatch = text.match(/Generated Rule:\s*([\s\S]*?)(?:\n\s*\n|Rule Details:|How It Works:|SQL Fragment Required:|$)/i);
  const preprocessingRuleMatch = text.match(/Preprocessing Rule(?:\s*\([^)]+\))?:\s*([\s\S]*?)(?:\n\s*\n|Rule Details:|How It Works:|SQL Fragment Required:|$)/i);
  const transformationLogicMatch = text.match(
    /Transformation Logic(?:\s*\(SQL\))?:\s*([\s\S]*?)(?:\n\s*\n|This rule will:|Rule Details:|How It Works:|Status:|$)/i,
  );
  const sourceLineMatch = text.match(/Source(?: Attribute[s]?)?:\s*([^\n|]+)/i);
  const targetLineMatch = text.match(/Target Attribute:\s*([^\n|]+)/i);
  const confidenceMatch = text.match(/Confidence:\s*(\d{1,3})%/i);
  const processingOrderMatch = text.match(/Processing Order:\s*(\d+)/i);
  const typeMatch = text.match(/Type:\s*([^\n]+)/i);
  const outputColumnMatch = text.match(/Output Column Name:\s*([^\n]+)/i);

  const parsedRule = (
    codeBlockMatch?.[1] ||
    transformationLogicMatch?.[1] ||
    generatedRuleMatch?.[1] ||
    preprocessingRuleMatch?.[1] ||
    ""
  )
    .replace(/\*\*/g, "")
    .trim();

  const parseSourceList = (raw: string | undefined) =>
    (raw ?? "")
      .split(",")
      .map((part) => part.replace(/[`"]/g, "").trim())
      .filter(Boolean);

  return {
    rule: parsedRule || null,
    sourceAttributes: parseSourceList(sourceLineMatch?.[1]),
    targetAttribute: targetLineMatch?.[1]?.replace(/[`"]/g, "").trim() || null,
    confidenceScore: confidenceMatch ? Math.max(0, Math.min(1, Number(confidenceMatch[1]) / 100)) : null,
    processingOrder: processingOrderMatch ? Number(processingOrderMatch[1]) : null,
    ruleType: typeMatch?.[1]?.replace(/[`"]/g, "").trim() || null,
    outputColumnName: outputColumnMatch?.[1]?.replace(/[`"]/g, "").trim() || null,
    narrative: text,
  };
}

function buildReviewSummary(
  response: STTMBuilderEnvelopeResponse,
  pendingReviews: PendingAiMappingReview[],
): string {
  const firstReview = pendingReviews[0];
  if (!firstReview) {
    return "Done.";
  }

  const reviewCount = pendingReviews.length;
  const resolved = resolveAgentResponseParts(response);
  const structuredResult = resolved.result;
  const isTransformation =
    resolved.agent === "TRANSFORMATION_AGENT" ||
    (!!structuredResult && "rules" in structuredResult);
  const lines: string[] = [];

  lines.push(
    isTransformation ? "## Transformation Suggestion" : "## Mapping Suggestion",
  );
  lines.push(
    reviewCount > 1
      ? `- Prepared **${reviewCount}** suggestions. Review **${firstReview.targetColumn}** first.`
      : `- Prepared a suggestion for **${firstReview.targetColumn}**.`,
  );
  if (firstReview.sourceAttributes.length > 0) {
    lines.push(`- **Source context:** ${firstReview.sourceAttributes.join(", ")}`);
  }
  if (isTransformation && firstReview.preprocessingRule) {
    lines.push(`- **Rule type:** ${firstReview.preprocessingRuleType ?? "Custom"}`);
    lines.push("### Proposed SQL");
    lines.push("```sql");
    lines.push(firstReview.preprocessingRule);
    lines.push("```");
  } else if (firstReview.preprocessingRule) {
    lines.push(`- **Suggested rule:** ${firstReview.preprocessingRule}`);
  }
  if (firstReview.preprocessingNlRule) {
    lines.push(`- **Why this helps:** ${firstReview.preprocessingNlRule}`);
  } else if (firstReview.confidenceReason) {
    lines.push(`- **Why this fits:** ${firstReview.confidenceReason}`);
  }
  if (firstReview.candidateSourceAttributes.length > 0) {
    lines.push(`- **Alternatives considered:** ${firstReview.candidateSourceAttributes.join(", ")}`);
  }
  if (resolved.warnings.length > 0) {
    lines.push("### Watchouts");
    for (const warning of resolved.warnings) {
      lines.push(`- ${warning}`);
    }
  }
  lines.push(
    "Apply it below, make further changes, or dismiss it without changing the current mapping.",
  );

  return lines.join("\n");
}

function buildPendingAiMappingReviews(
  mappings: MappingState[],
  selectedMappingIds: string[],
  activeMappingId: string | null,
  response: STTMBuilderEnvelopeResponse,
): PendingAiMappingReview[] {
  const resolved = resolveAgentResponseParts(response);
  return buildPendingAiMappingReviewRows(mappings, selectedMappingIds, activeMappingId, response).map((review) => ({
    ...review,
    generatedByRequestId: response.request_id ?? null,
    artifactType: resolved.artifactType ?? null,
  }));
}

function buildPendingAiMappingReviewRows(
  mappings: MappingState[],
  selectedMappingIds: string[],
  activeMappingId: string | null,
  response: STTMBuilderEnvelopeResponse,
): PendingAiMappingReview[] {
  const findMappingByTarget = (targetAttribute: string | null | undefined) => {
    if (!targetAttribute) {
      return null;
    }
    const normalizedTargets = targetKeyVariants(targetAttribute);
    return (
      candidateMappings.find((item) =>
        Array.from(normalizedTargets).some((target) =>
          targetKeyVariants(item.targetColumn).has(target),
        ),
      ) ??
      mappings.find((item) =>
        Array.from(normalizedTargets).some((target) =>
          targetKeyVariants(item.targetColumn).has(target),
        ),
      ) ??
      null
    );
  };
  const candidateMappings =
    selectedMappingIds.length > 0
      ? mappings.filter((item) => selectedMappingIds.includes(item.id))
      : activeMappingId
        ? mappings.filter((item) => item.id === activeMappingId)
        : mappings;
  const resolved = resolveAgentResponseParts(response);
  const result = getStructuredAgentResult(response);
  if (!result) {
    const artifact = resolved.artifact;
    const sqlText =
      artifact && typeof artifact.sql_text === "string" ? artifact.sql_text.trim() : "";
    if (
      resolved.artifactType === "transformation_rules" &&
      sqlText &&
      candidateMappings.length === 1
    ) {
      const mapping = candidateMappings[0];
      if (!mapping) {
        return [];
      }
      const sourceAttributes =
        mapping.sourceColumns && mapping.sourceColumns.length
          ? mapping.sourceColumns
          : (mapping.sourceColumn ?? "")
              .split(",")
              .map((part) => part.trim())
              .filter(Boolean);
      return [
        {
          mappingId: mapping.id,
          targetColumn: mapping.targetColumn,
          sourceAttributes,
          confidenceScore: mapping.confidenceScore ?? (sourceAttributes.length ? 0.9 : 0.72),
          confidenceReason:
            sourceAttributes.length > 0
              ? "The rule is scoped to the selected mapping and can be reviewed before applying."
              : "The rule was generated for the selected target attribute and still needs source review.",
          candidateSourceAttributes: mapping.candidateSourceColumns ?? [],
          unmatchedReason: mapping.unmatchedReason ?? null,
          preprocessingRule: sqlText,
          preprocessingRuleType: inferPreprocessingRuleType(sqlText),
          preprocessingNlRule: resolved.message || mapping.nlRule || null,
          processingOrder:
            mapping.loadOrder && !Number.isNaN(Number(mapping.loadOrder))
              ? Number(mapping.loadOrder)
              : null,
          description: mapping.description ?? null,
        },
      ];
    }
    return [];
  }

  if ("mappings" in result) {
    const reviews: PendingAiMappingReview[] = [];
    for (const mapping of candidateMappings) {
      if (!mapping) continue;

      const responseEntry = Object.entries(result.mappings).find(([target]) =>
        targetKeyVariants(target).has(normalizeTargetKey(mapping.targetColumn)),
      )?.[1];
      if (!responseEntry) continue;

      reviews.push({
        mappingId: mapping.id,
        targetColumn: mapping.targetColumn,
        sourceAttributes: responseEntry.source_attributes ?? [],
        confidenceScore: responseEntry.confidence_score ?? 0,
        confidenceReason: responseEntry.confidence_reason ?? null,
        candidateSourceAttributes: responseEntry.candidate_source_attributes ?? [],
        unmatchedReason: responseEntry.unmatched_reason ?? null,
        preprocessingRule: responseEntry.preprocessing_rule ?? null,
        preprocessingRuleType: responseEntry.preprocessing_rule_type ?? null,
        preprocessingNlRule: responseEntry.preprocessing_nl_rule ?? null,
        processingOrder: responseEntry.processing_order ?? null,
        description: responseEntry.description ?? null,
        mappingMode: responseEntry.mapping_mode ?? "source",
        constantValue: responseEntry.constant_value ?? null,
        attributeName: responseEntry.attribute_name ?? null,
        sourceDependencies: responseEntry.source_dependencies ?? responseEntry.source_attributes ?? [],
        valueBindingIds: responseEntry.value_binding_ids ?? [],
        transformationClassification: responseEntry.transformation_classification ?? null,
        precedentDecision: responseEntry.precedent_decision ?? null,
        precedentMappingId: responseEntry.precedent_mapping_id ?? null,
        overrideEvidence: responseEntry.override_evidence ?? [],
      });
    }

    if (reviews.length === 0 && candidateMappings.length === 1 && Object.keys(result.mappings).length === 1) {
      const mapping = candidateMappings[0];
      const responseEntry = Object.values(result.mappings)[0];
      reviews.push({
        mappingId: mapping.id,
        targetColumn: mapping.targetColumn,
        sourceAttributes: responseEntry.source_attributes ?? [],
        confidenceScore: responseEntry.confidence_score ?? mapping.confidenceScore ?? 0,
        confidenceReason: responseEntry.confidence_reason ?? null,
        candidateSourceAttributes: responseEntry.candidate_source_attributes ?? [],
        unmatchedReason: responseEntry.unmatched_reason ?? null,
        preprocessingRule: responseEntry.preprocessing_rule ?? null,
        preprocessingRuleType: responseEntry.preprocessing_rule_type ?? null,
        preprocessingNlRule: responseEntry.preprocessing_nl_rule ?? null,
        processingOrder: responseEntry.processing_order ?? null,
        description: responseEntry.description ?? mapping.description ?? null,
        mappingMode: responseEntry.mapping_mode ?? "source",
        constantValue: responseEntry.constant_value ?? null,
        attributeName: responseEntry.attribute_name ?? null,
        sourceDependencies: responseEntry.source_dependencies ?? responseEntry.source_attributes ?? [],
        valueBindingIds: responseEntry.value_binding_ids ?? [],
        transformationClassification: responseEntry.transformation_classification ?? null,
        precedentDecision: responseEntry.precedent_decision ?? null,
        precedentMappingId: responseEntry.precedent_mapping_id ?? null,
        overrideEvidence: responseEntry.override_evidence ?? [],
      });
    }

    if (reviews.length === 0 && Object.keys(result.mappings).length === 1) {
      const [targetAttribute, responseEntry] = Object.entries(result.mappings)[0];
      const mapping = findMappingByTarget(targetAttribute);
      if (mapping) {
        reviews.push({
          mappingId: mapping.id,
          targetColumn: mapping.targetColumn,
          sourceAttributes: responseEntry.source_attributes ?? [],
          confidenceScore: responseEntry.confidence_score ?? mapping.confidenceScore ?? 0,
          confidenceReason: responseEntry.confidence_reason ?? null,
          candidateSourceAttributes: responseEntry.candidate_source_attributes ?? [],
          unmatchedReason: responseEntry.unmatched_reason ?? null,
          preprocessingRule: responseEntry.preprocessing_rule ?? null,
          preprocessingRuleType: responseEntry.preprocessing_rule_type ?? null,
          preprocessingNlRule: responseEntry.preprocessing_nl_rule ?? null,
          processingOrder: responseEntry.processing_order ?? null,
          description: responseEntry.description ?? mapping.description ?? null,
          mappingMode: responseEntry.mapping_mode ?? "source",
          constantValue: responseEntry.constant_value ?? null,
          attributeName: responseEntry.attribute_name ?? null,
          sourceDependencies: responseEntry.source_dependencies ?? responseEntry.source_attributes ?? [],
          valueBindingIds: responseEntry.value_binding_ids ?? [],
          transformationClassification: responseEntry.transformation_classification ?? null,
          precedentDecision: responseEntry.precedent_decision ?? null,
          precedentMappingId: responseEntry.precedent_mapping_id ?? null,
          overrideEvidence: responseEntry.override_evidence ?? [],
        });
      }
    }

    return reviews;
  }

  if (!("rules" in result)) {
    return [];
  }

  const reviews: PendingAiMappingReview[] = [];
  for (const mapping of candidateMappings) {
    if (!mapping) continue;

    const responseRule = result.rules.find((rule) =>
      targetKeyVariants(rule.target_attribute).has(normalizeTargetKey(mapping.targetColumn)),
    );
    if (!responseRule) continue;

    const sourceAttributes =
      mapping.sourceColumns && mapping.sourceColumns.length
        ? mapping.sourceColumns
        : (mapping.sourceColumn ?? "")
            .split(",")
            .map((part) => part.trim())
            .filter(Boolean);
    const inferredRuleType = inferPreprocessingRuleType(responseRule.rule);
    const nlRule = responseRule.description?.trim() || responseRule.rule.trim();

    reviews.push({
      mappingId: mapping.id,
      targetColumn: mapping.targetColumn,
      sourceAttributes,
      confidenceScore: mapping.confidenceScore ?? (sourceAttributes.length ? 0.9 : 0.72),
      confidenceReason:
        sourceAttributes.length > 0
          ? "The rule is scoped to the currently selected mapping and uses its active source context."
          : "The rule was generated from the target attribute context and still needs a source selection review.",
      candidateSourceAttributes: mapping.candidateSourceColumns ?? [],
      unmatchedReason: mapping.unmatchedReason ?? null,
      preprocessingRule: responseRule.rule,
      preprocessingRuleType: inferredRuleType,
      preprocessingNlRule: nlRule,
      processingOrder:
        mapping.loadOrder && !Number.isNaN(Number(mapping.loadOrder))
          ? Number(mapping.loadOrder)
          : null,
      description: responseRule.description ?? mapping.description ?? null,
      valueBindingIds: responseRule.value_binding_ids ?? [],
    });
  }

  if (reviews.length === 0 && candidateMappings.length === 1 && result.rules.length === 1) {
    const mapping = candidateMappings[0];
    const responseRule = result.rules[0];
    const sourceAttributes =
      mapping.sourceColumns && mapping.sourceColumns.length
        ? mapping.sourceColumns
        : (mapping.sourceColumn ?? "")
            .split(",")
            .map((part) => part.trim())
            .filter(Boolean);
    const inferredRuleType = inferPreprocessingRuleType(responseRule.rule);
    reviews.push({
      mappingId: mapping.id,
      targetColumn: mapping.targetColumn,
      sourceAttributes,
      confidenceScore: mapping.confidenceScore ?? (sourceAttributes.length ? 0.9 : 0.72),
      confidenceReason:
        sourceAttributes.length > 0
          ? "The rule uses the current mapping context."
          : "The rule was generated for the current target attribute; its source is not specified.",
      candidateSourceAttributes: mapping.candidateSourceColumns ?? [],
      unmatchedReason: mapping.unmatchedReason ?? null,
      preprocessingRule: responseRule.rule,
      preprocessingRuleType: inferredRuleType,
      preprocessingNlRule: responseRule.description?.trim() || responseRule.rule.trim(),
      processingOrder:
        mapping.loadOrder && !Number.isNaN(Number(mapping.loadOrder))
          ? Number(mapping.loadOrder)
          : null,
      description: responseRule.description ?? mapping.description ?? null,
      valueBindingIds: responseRule.value_binding_ids ?? [],
    });
  }

  if (reviews.length === 0 && result.rules.length === 1) {
    const responseRule = result.rules[0];
    const mapping = findMappingByTarget(responseRule.target_attribute);
    if (mapping) {
      const sourceAttributes =
        mapping.sourceColumns && mapping.sourceColumns.length
          ? mapping.sourceColumns
          : (mapping.sourceColumn ?? "")
              .split(",")
              .map((part) => part.trim())
              .filter(Boolean);
      const inferredRuleType = inferPreprocessingRuleType(responseRule.rule);
      reviews.push({
        mappingId: mapping.id,
        targetColumn: mapping.targetColumn,
        sourceAttributes,
        confidenceScore: mapping.confidenceScore ?? (sourceAttributes.length ? 0.9 : 0.72),
        confidenceReason: "Matched the generated rule to the current target attribute.",
        candidateSourceAttributes: mapping.candidateSourceColumns ?? [],
        unmatchedReason: mapping.unmatchedReason ?? null,
        preprocessingRule: responseRule.rule,
        preprocessingRuleType: inferredRuleType,
        preprocessingNlRule: responseRule.description?.trim() || responseRule.rule.trim(),
        processingOrder:
          mapping.loadOrder && !Number.isNaN(Number(mapping.loadOrder))
            ? Number(mapping.loadOrder)
            : null,
        description: responseRule.description ?? mapping.description ?? null,
        valueBindingIds: responseRule.value_binding_ids ?? [],
      });
    }
  }

  if (reviews.length === 0) {
    const narrative = extractNarrativeReviewFields(response);
    const mapping = findMappingByTarget(narrative?.targetAttribute) ?? (candidateMappings.length === 1 ? candidateMappings[0] : null);
    if (narrative?.rule) {
      const sourceAttributes =
        narrative.sourceAttributes.length > 0
          ? narrative.sourceAttributes
          : mapping?.sourceColumns && mapping.sourceColumns.length
            ? mapping.sourceColumns
            : ((mapping?.sourceColumn ?? "")
                .split(",")
                .map((part) => part.trim())
                .filter(Boolean));
      if (!mapping) {
        return reviews;
      }
      reviews.push({
        mappingId: mapping.id,
        targetColumn: mapping.targetColumn,
        sourceAttributes,
        confidenceScore: narrative.confidenceScore ?? mapping.confidenceScore ?? (sourceAttributes.length ? 0.88 : 0.72),
        confidenceReason: "Parsed from the agent response for the current mapping row and held for your approval.",
        candidateSourceAttributes: mapping.candidateSourceColumns ?? [],
        unmatchedReason: mapping.unmatchedReason ?? null,
        preprocessingRule: narrative.rule,
        preprocessingRuleType: narrative.ruleType ?? inferPreprocessingRuleType(narrative.rule),
        preprocessingNlRule: narrative.narrative,
        processingOrder:
          narrative.processingOrder ??
          (mapping.loadOrder && !Number.isNaN(Number(mapping.loadOrder))
            ? Number(mapping.loadOrder)
            : null),
        description:
          narrative.outputColumnName
            ? `AI suggestion prepared for ${mapping.targetColumn} with output column ${narrative.outputColumnName}.`
            : mapping.description ?? null,
      });
    }
  }

  return reviews;
}

function inferPreprocessingRuleType(rule: string | null | undefined): string | null {
  const trimmed = rule?.trim();
  if (!trimmed) return null;

  const upper = trimmed.toUpperCase();
  if (upper === "DIRECT") return "Direct";
  if (
    [
      "UPPER",
      "LOWER",
      "TRIM",
      "CAST",
      "COALESCE",
      "DATE_FORMAT",
      "SUBSTRING",
      "REPLACE",
      "NULLIF",
      "CONCATENATE",
    ].includes(upper)
  ) {
    return upper;
  }
  return "Custom";
}

function isStructuredSqlExpression(rule: string | null | undefined) {
  const trimmed = rule?.trim();
  if (!trimmed) return false;

  const upper = trimmed.toUpperCase();
  if (
    [
      "DIRECT",
      "UPPER",
      "LOWER",
      "TRIM",
      "CAST",
      "COALESCE",
      "DATE_FORMAT",
      "SUBSTRING",
      "REPLACE",
      "NULLIF",
      "CONCATENATE",
    ].includes(upper)
  ) {
    return false;
  }

  return /[().\s,]/.test(trimmed);
}

function applyMappingSuggestion(mapping: MappingState, suggestion: PendingAiMappingReview | {
  sourceAttributes: string[];
  confidenceScore: number;
  confidenceReason?: string | null;
  candidateSourceAttributes?: string[];
  unmatchedReason?: string | null;
  preprocessingRule?: string | null;
  preprocessingRuleType?: string | null;
  preprocessingNlRule?: string | null;
  processingOrder?: number | null;
  description?: string | null;
  usedInferenceIds?: string[];
  usedRecommendationIds?: string[];
  usedLearningIds?: string[];
  mappingMode?: "source" | "constant" | "attribute";
  constantValue?: string | null;
  attributeName?: string | null;
  sourceDependencies?: string[];
  valueBindingIds?: string[];
  transformationClassification?: string | null;
  precedentDecision?: string | null;
  precedentMappingId?: string | null;
  overrideEvidence?: string[];
}) {
  const mappingMode =
    suggestion.mappingMode === "constant"
      ? "constant"
      : suggestion.mappingMode === "attribute"
        ? "attribute"
        : "source";
  const sourceAttributes =
    mappingMode === "constant" || mappingMode === "attribute"
      ? []
      : suggestion.sourceAttributes ?? [];
  const sourceColumn = sourceAttributes.length ? sourceAttributes.join(", ") : null;
  const inferredRuleType = suggestion.preprocessingRuleType?.trim() || null;
  const inferredRule = suggestion.preprocessingRule?.trim() || null;
  // Direct responses sometimes contain natural-language instructions in the
  // rule field. They are never SQL; compilation uses the selected source.
  const shouldPersistExpression = !["DIRECT", "IDENTITY"].includes(inferredRuleType?.toUpperCase() ?? "")
    && isStructuredSqlExpression(inferredRule);
  const shouldUseCustomRule =
    (inferredRuleType?.toUpperCase() === "CUSTOM" || inferredRuleType === null) &&
    !!inferredRule &&
    !["DIRECT", "UPPER", "LOWER", "TRIM", "CAST", "COALESCE", "DATE_FORMAT", "SUBSTRING", "REPLACE", "NULLIF", "CONCATENATE"].includes(inferredRule.toUpperCase());
  const nextRule =
    inferredRuleType === "Direct"
      ? "Direct"
      : shouldUseCustomRule
        ? "Custom"
        : inferredRuleType || inferredRule || (sourceAttributes.length ? "Direct" : "Select...");

  mapping.mappingMode = mappingMode;
  mapping.constantValue =
    mappingMode === "constant" || mappingMode === "attribute"
      ? suggestion.constantValue ?? null
      : null;
  mapping.attributeName = mappingMode === "attribute"
    // PROJECT_VALUE answers name the firm value by placeholder ($TransactionFirmID).
    ? suggestion.attributeName
      ?? (isValuePlaceholder(suggestion.constantValue) ? String(suggestion.constantValue).trim().slice(1) : null)
    : null;
  mapping.sourceColumns = sourceAttributes;
  mapping.sourceColumn = sourceColumn;
  mapping.confidenceScore = suggestion.confidenceScore ?? 0;
  mapping.confidenceReason = suggestion.confidenceReason ?? null;
  mapping.manuallyEditedAfterAutoMap = false;
  mapping.manuallySaved = false;
  mapping.learningOrigin = null;
  mapping.candidateSourceColumns = suggestion.candidateSourceAttributes ?? [];
  mapping.unmatchedReason = suggestion.unmatchedReason ?? null;
  mapping.usedInferenceIds = suggestion.usedInferenceIds ?? [];
  mapping.usedRecommendationIds = suggestion.usedRecommendationIds ?? [];
  mapping.usedLearningIds = suggestion.usedLearningIds ?? [];
  mapping.aiSuggestedRule = inferredRule;
  mapping.aiSuggestedRuleType = inferredRuleType;
  mapping.rule = mappingMode === "constant" || mappingMode === "attribute" ? "Value" : nextRule;
  mapping.expression =
    mappingMode === "constant" || mappingMode === "attribute"
      ? null
      : (shouldPersistExpression ? inferredRule : null);
  mapping.nlRule = suggestion.preprocessingNlRule ?? mapping.nlRule ?? null;
  mapping.loadOrder =
    suggestion.processingOrder !== null && suggestion.processingOrder !== undefined
      ? String(suggestion.processingOrder)
      : mapping.loadOrder ?? null;
  if (!mapping.descriptionEdited) {
    mapping.description = suggestion.description ?? mapping.description ?? null;
  }
  mapping.sourceDependencies = suggestion.sourceDependencies ?? sourceAttributes;
  mapping.valueBindingIds = suggestion.valueBindingIds ?? [];
  mapping.transformationClassification = suggestion.transformationClassification ?? null;
  mapping.precedentDecision = suggestion.precedentDecision ?? null;
  mapping.precedentMappingId = suggestion.precedentMappingId ?? null;
  mapping.overrideEvidence = suggestion.overrideEvidence ?? [];
  const requiresReview =
    suggestion.transformationClassification === "unresolved"
    || (mappingMode === "source" && !["DIRECT", "IDENTITY"].includes(nextRule.toUpperCase())
        && !shouldPersistExpression);
  const applicable = !requiresReview && (
    (mappingMode === "source" && shouldPersistExpression && "artifactType" in suggestion
      && ["transformation_rules", "deep_transformation_rule"].includes(suggestion.artifactType ?? ""))
    || (mappingMode === "constant" && mapping.constantValue !== null)
    || (mappingMode === "attribute" && Boolean(mapping.attributeName))
    || sourceAttributes.length > 0);
  mapping.status = rowMappingStatus(mapping);
  return applicable;
}

function normalizeSemanticContextItems(
  items: Array<Record<string, unknown>> | SemanticContextItem[] | null | undefined,
): SemanticContextItem[] | null {
  if (!Array.isArray(items) || items.length === 0) {
    return null;
  }
  return items as SemanticContextItem[];
}

function applySemanticRefreshToState(
  state: SttmBuilderState,
  refresh: SemanticRefreshResult,
) {
  state.semanticBundleId = refresh.bundle_id;
  state.semanticBundleLabel = refresh.bundle_label ?? state.semanticBundleLabel;
  state.semanticLevel = refresh.achieved_level ?? state.semanticLevel;
  state.semanticStatus = refresh.status ?? state.semanticStatus;
  state.semanticViewName = refresh.semantic_view_name ?? null;
  state.semanticContextSummary = refresh.summary ?? state.semanticContextSummary;
  state.semanticContextItems =
    normalizeSemanticContextItems(refresh.semantic_context) ?? state.semanticContextItems;
  state.semanticLineage = Array.isArray(refresh.lineage) ? refresh.lineage : state.semanticLineage;
  state.semanticDatahubContext = null;
  state.datahubStatus = null;
}

function extractSemanticViewNameFromStatus(
  status: Record<string, unknown> | null | undefined,
  fallback: string | null,
): string | null {
  if (!status || typeof status !== 'object') {
    return fallback;
  }
  if (!Object.prototype.hasOwnProperty.call(status, 'semantic_view_name')) {
    return fallback;
  }
  const value = status.semantic_view_name;
  return typeof value === 'string' && value.trim() ? value : null;
}

function normalizeSemanticIdentifier(value: string | null | undefined): string {
  return String(value ?? '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]/g, '');
}

function estimateAutoMapComplexity(
  targetAttribute: string,
  sourceColumnNames: string[],
): number {
  const targetKey = normalizeSemanticIdentifier(targetAttribute);
  if (!targetKey) {
    return 99;
  }
  const normalizedSources = sourceColumnNames.map((name) => normalizeSemanticIdentifier(name));
  if (normalizedSources.includes(targetKey)) {
    return 0;
  }
  if (normalizedSources.some((name) => name.endsWith(targetKey) || targetKey.endsWith(name))) {
    return 1;
  }
  if (normalizedSources.some((name) => name.includes(targetKey) || targetKey.includes(name))) {
    return 2;
  }
  return 3;
}

type AutoMapPreservationReview = AutoMappingReview & {
  preserved_count?: number;
  newly_mapped_count?: number;
  baseline_retained_count?: number;
  proposed_count?: number;
  execution_blocked_count?: number;
  unresolved_values_count?: number;
};

function autoMapRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function autoMapCount(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}

function extractAutoMapPreservation(response: STTMBuilderEnvelopeResponse) {
  // Only the proxy response's explicit instruction is authoritative. Never use
  // request/context metadata or a row's existing MAPPED flag as validation.
  const meta = autoMapRecord(response.meta);
  const instruction = autoMapRecord(meta?.automap_baseline_preservation);
  const targets = meta?.automap_preserved_targets;
  if (response.operation !== "sttm.auto_map"
    || instruction?.instruction !== "preserve_frontend_rows"
    || instruction.apply_preserved_mappings !== false
    || !Array.isArray(targets) || !targets.every((target) => typeof target === "string")) return null;
  const resolution = autoMapRecord(meta?.automap_resolution);
  return {
    targets: targets as string[],
    diagnostics: Array.isArray(resolution?.targets)
      ? resolution.targets.map(autoMapRecord).filter((item): item is Record<string, unknown> => item !== null)
      : [],
  };
}

function extractAutoMappingReview(
  response: STTMBuilderEnvelopeResponse,
): AutoMapPreservationReview | null {
  const value = autoMapRecord(autoMapRecord(response.meta)?.auto_mapping_review);
  if (!value) return null;
  const review = value as Partial<AutoMappingReview>;
  if (typeof review.headline !== "string" || !Array.isArray(review.recommendations)) {
    return null;
  }
  const preservation = extractAutoMapPreservation(response);
  const valueLists = preservation?.diagnostics.map((item) => item.unresolved_values);
  const unresolvedValueCount = valueLists?.length && valueLists.every((items) =>
    Array.isArray(items) && items.every((item) => typeof item === "string"))
    ? new Set((valueLists as string[][]).flat()).size
    : undefined;
  return {
    ...review as AutoMappingReview,
    preserved_count: autoMapCount(value.preserved_count),
    newly_mapped_count: autoMapCount(value.newly_mapped_count),
    baseline_retained_count: autoMapCount(value.baseline_retained_count),
    proposed_count: autoMapCount(value.proposed_count),
    execution_blocked_count: autoMapCount(value.execution_blocked_count),
    unresolved_values_count: autoMapCount(value.unresolved_values_count) ?? unresolvedValueCount,
  };
}

export function autoMapCompletionCounts(state: SttmBuilderState, targetNames: string[], requestId: string, _unresolved: number) {
  void _unresolved; // Count unresolved rows from the resulting state, not model estimates.
  const run = state.autoMapRun;
  const rows = state.mappings.filter(row => targetNames.some(name => normalizeTargetKey(name) === normalizeTargetKey(row.targetColumn)));
  const original = (id: string) => run?.requestId === requestId ? run.baseline[id] : undefined;
  const current = rows.filter(row => row.aiGeneration?.generationId === requestId);
  // Old durable jobs retain their original review-queue counting contract.
  if (!current.length && !rows.some(row => row.aiGeneration)) {
  const pending = state.pendingAiMappingReviews.filter(review => review.autoMapRunId === requestId
    && targetNames.some(name => normalizeTargetKey(name) === normalizeTargetKey(review.targetColumn)));
  return {
    newMappings: rows.filter(row => {
      const baseline = original(row.id);
      return baseline && !run?.manualEditsDuringRun?.includes(row.id) && !autoMapHasDefinition(baseline) && hasMappingDefinition(row)
        && autoMapInputSignature(row) !== autoMapInputSignature(baseline);
    }).length,
    newProposals: pending.filter(review => !autoMapHasDefinition(original(review.mappingId) ?? {} as MappingState)).length,
    replacementProposals: pending.filter(review => autoMapHasDefinition(original(review.mappingId) ?? {} as MappingState)).length,
    preservedDefinitions: rows.filter(row => {
      const baseline = original(row.id);
      return baseline && autoMapHasDefinition(baseline)
        && autoMapInputSignature(row) === autoMapInputSignature(baseline);
    }).length,
    unresolved: rows.filter(row => rowMappingStatus(row, selectionValidationSignature(state)) === "UNMAPPED").length,
  };
  }
  const count = (outcome: string) => current.filter(row => row.aiGeneration?.outcome === outcome).length;
  const supported = current.filter(row => row.aiGeneration?.supportedProposal).length;
  // Drafts written into rows, split by whether the backend's checks approved them.
  const applied = current.filter(row => ["applied", "replaced", "unchanged"].includes(row.aiGeneration?.outcome ?? ""));
  const checked = applied.some(row => row.aiGeneration?.validationStatus !== undefined);
  const byCheck = (status: string) => applied.filter(row => row.aiGeneration?.validationStatus === status).length;
  return {
    requested: targetNames.length,
    processed: current.length,
    supportedProposals: supported,
    newMappings: count("applied"),
    replaced: count("replaced"),
    unchanged: count("unchanged"),
    heldForEdits: count("held"),
    ...(checked ? {approved: byCheck("valid"), needsCheck: byCheck("unvalidated"), invalid: byCheck("invalid")} : {}),
    withoutSupportedProposal: targetNames.length - supported,
    newProposals: current.filter(row => row.aiGeneration?.supportedProposal && !autoMapHasDefinition(original(row.id) ?? {} as MappingState)).length,
    replacementProposals: current.filter(row => row.aiGeneration?.supportedProposal && autoMapHasDefinition(original(row.id) ?? {} as MappingState)).length,
    preservedDefinitions: rows.filter(row => autoMapHasDefinition(original(row.id) ?? {} as MappingState)
      && !["applied", "replaced"].includes(row.aiGeneration?.generationId === requestId ? row.aiGeneration.outcome : "")).length,
    unresolved: targetNames.length - supported,
  };
}

export function autoMapCompletionMessage(total: number, counts: {
  newMappings: number; newProposals: number; replacementProposals: number; preservedDefinitions: number; unresolved: number;
  replaced?: number; unchanged?: number; heldForEdits?: number; supportedProposals?: number;
  approved?: number; needsCheck?: number; invalid?: number;
}) {
  if (counts.replaced === undefined) {
  return `Auto-map processed ${total} targets: ${counts.newMappings} new mappings applied, ${counts.newProposals} new proposals, `
    + `${counts.replacementProposals} replacement proposals available, ${counts.preservedDefinitions} existing definitions retained, `
    + `${counts.unresolved} with no suggestion returned.`;
  }
  if (counts.approved !== undefined) {
    const needsCheck = counts.needsCheck ?? 0, invalid = counts.invalid ?? 0;
    return `Auto-map processed ${total} targets: ${counts.approved} approved, ${needsCheck + invalid} drafts to review `
      + `(${needsCheck} need a check, ${invalid} invalid), ${counts.unresolved} without a supported proposal; `
      + `${counts.replaced ?? 0} definitions replaced, ${counts.unchanged ?? 0} reevaluated and unchanged, `
      + `${counts.heldForEdits ?? 0} held for your edits.`;
  }
  return `Auto-map processed ${total} targets: ${counts.newMappings} new mappings applied, ${counts.replaced ?? 0} definitions replaced, `
    + `${counts.unchanged ?? 0} reevaluated and unchanged, ${counts.heldForEdits ?? 0} held for your edits, `
    + `${counts.unresolved} without a supported proposal.`;
}

// Fixed server prefix (automap_batch.py) for targets whose agent call was skipped
// because their batch evidence could not fit; no model judged these targets.
const AUTO_MAP_BUDGET_SKIP_PREFIX = "Exact batch evidence exceeds the complete-message budget";

export function autoMapBudgetSkippedCount(review: AutoMappingReview | null | undefined): number {
  const targets = new Set((review?.recommendations ?? [])
    .filter(item => item.detail?.startsWith(AUTO_MAP_BUDGET_SKIP_PREFIX))
    .map(item => normalizeTargetKey(item.target_attribute)));
  return targets.size;
}

export function autoMapBudgetSkipNotice(skipped: number): string {
  return skipped > 0
    ? ` ${skipped} target(s) were not sent to the Auto-map Agent because their mapping evidence exceeded a size limit.`
    : "";
}

function formatAutoMappingReview(review: AutoMapPreservationReview): string {
  const actionRequired = review.recommendations.filter((item) => item.severity === "action_required");
  const needsReview = review.recommendations.filter((item) => item.severity === "review");
  const mappedReviewTargets = new Set(needsReview.map((item) => item.target_attribute));
  const completedWithoutReview =
    review.completed_without_review_count ?? Math.max(0, review.mapped_count - mappedReviewTargets.size);
  const lines = [
    "## Auto-map result",
    "",
    ...(review.preserved_count !== undefined || review.newly_mapped_count !== undefined
      ? [
          ...(review.preserved_count !== undefined ? [`- **Definitions preserved:** ${review.preserved_count}`] : []),
          ...(review.newly_mapped_count !== undefined ? [`- **Newly mapped:** ${review.newly_mapped_count} of ${review.total_count}`] : []),
          ...(review.baseline_retained_count !== undefined ? [`- **Existing rows retained:** ${review.baseline_retained_count}`] : []),
          ...(review.proposed_count !== undefined && review.newly_mapped_count !== undefined
            ? [`- **Replacement proposals (not applied):** ${Math.max(0, review.proposed_count - review.newly_mapped_count)}`] : []),
          ...(review.unresolved_values_count !== undefined ? [`- **Unresolved Values:** ${review.unresolved_values_count}`] : []),
          ...(review.execution_blocked_count !== undefined ? [`- **Targets blocked by unbound Values:** ${review.execution_blocked_count}`] : []),
          "- Preservation is not execution approval.",
        ]
      : [`- **Mapped:** ${review.mapped_count} of ${review.total_count}`]),
    `- **Completed with no issue detected:** ${completedWithoutReview}`,
    `- **Mapped but needs review:** ${review.mapped_with_review_count ?? mappedReviewTargets.size}`,
    `- **Still needs input:** ${review.action_required_count ?? review.unresolved_count}`,
  ];
  if (review.missing_derived_output_count > 0) {
    lines.push(
      "",
      "Historical learning was used as evidence only. It was not applied where the current source or derived-source contract does not expose the required output.",
    );
  }

  const appendRecommendationSection = (
    title: string,
    items: AutoMappingReview["recommendations"],
  ) => {
    if (!items.length) return;
    lines.push("", `## ${title}`);
    const byTarget = new Map<string, typeof items>();
    for (const item of items) {
      byTarget.set(item.target_attribute, [...(byTarget.get(item.target_attribute) ?? []), item]);
    }
    for (const [target, targetItems] of byTarget.entries()) {
      const candidates = Array.from(new Set(targetItems.flatMap((item) => item.candidate_sources))).slice(0, 4);
      const evidence = Array.from(new Set(targetItems.flatMap((item) => item.evidence_ids)));
      lines.push(
        "",
        `### ${target}`,
        `- **Issue:** ${targetItems.map((item) => item.title).join("; ")}`,
        `- **Why:** ${targetItems.map((item) => item.detail).filter(Boolean).join(" ")}`,
        `- **Next step:** ${targetItems.map((item) => item.recommended_action).join(" ")}`,
      );
      if (candidates.length) {
        lines.push(`- **Candidate sources:** ${candidates.join(", ")}`);
      }
      if (evidence.length) {
        const visibleEvidence = evidence.slice(0, 3);
        const remaining = evidence.length - visibleEvidence.length;
        lines.push(
          `- **Evidence:** ${visibleEvidence.join(", ")}${remaining > 0 ? ` (+${remaining} more)` : ""}`,
        );
      }
    }
  };

  appendRecommendationSection("Action required", actionRequired);
  appendRecommendationSection("Review before publishing", needsReview);

  if (!review.recommendations.length) {
    lines.push(
      "",
      "## Next check",
      "",
      "Preview representative data and review complex preprocessing rules before publishing.",
    );
  } else {
    lines.push(
      "",
      "## What is not listed",
      "",
      "Mappings counted as completed with no issue are not repeated above. Recommendations contain only unresolved items, missing source outputs, low-confidence mappings, or changes from linked precedent.",
    );
  }
  return lines.join("\n");
}

// ─── cache metadata ───────────────────────────────────────────────
export interface CacheMetadata {
  databasesFetchedAt: string | null;
  derivedSourcesFetchedAt: string | null;
  derivedSourcesScope?: "all";
}

const CACHE_FRESHNESS_MS = Number.MAX_SAFE_INTEGER; // Retain loaded workspace metadata until explicit invalidation.

function isCacheFresh(fetchedAt: string | null): boolean {
  if (!fetchedAt) return false;
  const fetchTime = new Date(fetchedAt).getTime();
  return Date.now() - fetchTime < CACHE_FRESHNESS_MS;
}

// ─── state shape ───────────────────────────────────────────────────
export type SttmBuilderState = {
  semanticDependencySignature?: string;
  autoMapOutcome?: Record<string, unknown> | null;
  autoMapRun?: {
    requestId: string;
    sttmId: string | null;
    projectId: string | null;
    baseline: Record<string, MappingState>;
    expectedInputs: Record<string, string>;
    targetNames?: string[];
    targetBindings?: Record<string,string>;
    reevaluateTargets?: string[];
    sharedInputs?: string;
    valuesRevision?: string;
    manualEditsDuringRun?: string[];
    deliveryTrace?: Array<{stage: string; at: number; checkpoint: string}>;
    processedTargetNames?: string[];
  } | null;
  sourceQueryModifiers?: Record<string, string>;
  sourceDatabases: DatabaseNode[];
  targetDatabases: DatabaseNode[];
  cacheMetadata: CacheMetadata;

  sources: TableNode[];
  targets: TableNode[];
  sourceInfo: SourceTargetInfo;
  targetInfo: SourceTargetInfo;

  sourceAttributeGroups: ColumnGroup[];
  targetAttributeGroup: ColumnGroup | null;

  mappingSuggestions: MappingSuggestion[];
  mappingLoading: boolean;

  chatMessages: ChatMessage[];
  chatLoading: boolean;
  assistantSignals: AssistantSignal[];
  assistantInferences: AssistantInferenceRecord[];
  assistantPreferences: AssistantPreferenceState;
  assistantUnreadCount: number;
  firRecommendations: FIRRecommendation[];
  firPrimaryQuestion: FIRRecommendation | null;
  firRecommendationLoading: boolean;
  firRecommendationCheckpoint: string | null;
  firRecommendationContextKey: string | null;
  mappingIntent: MappingIntent | null;
  agentThreadId: string | null;
  agentLogicalConversationId: string | null;
  agentPhysicalThreadSegment: number | null;
  agentParentMessageId: number | null;
  semanticBundleId: string | null;
  semanticBundleHash: string | null;
  learningContextId: string | null;
  learningContextHash: string | null;
  workspaceContextId: string | null;
  workspaceContextHash: string | null;
  workspaceContextSnapshotHash: string | null;
  workspaceContextPendingSnapshotHash: string | null;
  workspaceContextStatus: "idle" | "updating" | "ready" | "partial" | "failed";
  workspaceContextCacheStatus: string | null;
  workspaceContextError: string | null;
  semanticBundleLabel: string | null;
  semanticLevel: string | null;
  semanticStatus: string | null;
  semanticViewName: string | null;
  semanticContextSummary: Record<string, unknown> | null;
  semanticContextItems: SemanticContextItem[] | null;
  semanticLineage: Array<Record<string, unknown>>;
  semanticDatahubContext: Record<string, unknown> | null;
  datahubStatus: string | null;
  pendingDerivedSourceDraft: PendingDerivedSourceDraft | null;
  derivedSourceDraftRequested: boolean;

  session: UserSession | null;

  loadState: BuilderLoadState;
  errorState: BuilderErrorState;

  drivingTableId: string | null;
  relationships: JoinConfig[];
  relationshipCandidates: JoinConfig[];
  derivedSources: DerivedSource[];

  sourceFilterSql: string;
  sourceFilterGroups: RuleGroup[];
  sourceQuerySql: string;
  sourceGroupBySql: string;
  sourceOrderBySql: string;

  mappings: MappingState[];
  unassignedSqlExpressions: MappingState[];
  selectedMappingIds: string[];
  /**
   * Snapshots of mapping rows before the user's first edit in the current
   * unsaved manual-edit session. Used by Cancel to restore prior values.
   */
  pendingManualEditSnapshots: Record<string, MappingState>;
  /** When true, Auto-map is blocked because the user has unsaved manual edits. */
  autoMapBlockedByManualEdits: boolean;
  mappingSql: string;
  /** Semantic key of the workspace `mappingSql` was authored against. */
  compiledMappingScriptSql?: string;
  compiledMappingReady?: boolean;
  authoredSqlSemanticKey: string | null;
  /** Uploaded source identifiers that still need DATABASE.SCHEMA qualification. */
  unresolvedSourceTables: string[];
  mappingPreviewSql: string;
  mappingSqlVariant: "original" | "optimized" | null;
  compiledMappingSql: string;
  compiledMappingPreviewSql: string;
  compiledMappingContextHash: string | null;
  compiledMappingDisplayKey?: string | null;
  // Workspace signature (see mapping-validation.ts) of the last Compile & Validate that
  // the backend reported as execution-ready. Publishing requires it to match the current
  // workspace. Persisted through the snapshot's validation_history.
  sqlValidatedSignature: string | null;
  sourceValidation?: SourceValidation | null;
  validationValuesSignature?: string | null;
  isPreProcessModalOpen: boolean;
  activeMappingId: string | null;
  pendingAiMappingReviews: PendingAiMappingReview[];
  aiMappingReviewApplying?: "one" | "all" | null;
  autoMapStatusMessage: string | null;
  autoMapProcessingIds: string[];
  // Advisory only: mapped rows whose saved source relations were not resolvable
  // when the workspace reopened. Their persisted mapping status is preserved.
  pendingSourceReconciliation: string[];

  /** When true, mapping grid is sorted and grouped by auto-map confidence bands. */
  autoMapGroupingEnabled: boolean;
  activeSttmId: string | null;
  activeProjectId: string | null;
  activeSttmName: string | null;
  activeSttmDescription: string | null;
  activeProjectName: string | null;
  activeSnapshotId: string | null;
  sessionSavedAt: string | null;

  // Tracks the async "open STTM from backend" lifecycle so the UI can show loading/error states.
  openSttmStatus: 'idle' | 'loading' | 'success' | 'error';
  openSttmTargetPage: string | null;
  openSttmErrorMessage: string | null;
  openSttmRequestId: string | null;
  attributePendingRequests: Record<string, boolean>;
  attributeErrors: Record<string, string>;
  attributeRequestIds: { source: string | null; target: string | null };
  relationshipRequestId: string | null;
  relationshipScopeKey?: string;
};

export function snapshotFromState(
  state: SttmBuilderState,
  action: WorkbenchCheckpoint,
  options: {
    page?: string;
    surface?: string;
    milestone?: string;
    semanticBundleId?: string | null;
    semanticViewName?: string | null;
    scopeType?: "project" | "schema" | "table" | "table_set" | "target" | "mapping" | "column" | "derived_source" | null;
    candidateAction?: string | null;
    browsingContext?: {
      side?: "source" | "target" | null;
      database?: string | null;
      schema?: string | null;
      visible_candidate_tables?: string[];
      search_text?: string | null;
    } | null;
  } = {},
) {
  const selectedSources = resolveSelectedSourceTables(state);
  const target = resolveSelectedTargetTable(state) ?? null;
  const assistantRequest = action === "assistant.requested";
  const includeConversation = assistantRequest || action === "transformation.requested";
  const sql = assistantRequest ? selectAssistantMappingSql(state) : state;
  const includeCompiledSql = !assistantRequest || Boolean(selectRetainedCompiledSql(state));
  return buildWorkbenchContextSnapshot({
    action,
    milestone: options.milestone,
    page: options.page ?? (state.targetAttributeGroup ? "mapping" : "builder"),
    surface: options.surface ?? (state.targetAttributeGroup ? "MAPPING" : "SOURCE_SELECTION"),
    sessionId: state.session ? String(state.session.user_id) : null,
    threadId: includeConversation ? state.agentThreadId : null,
    projectId: state.activeProjectId,
    projectName: state.activeProjectName,
    sttmId: state.activeSttmId,
    sttmName: state.activeSttmName,
    mappingLifecycle: state.mappingIntent?.lifecycle ?? (state.activeSttmId ? "update" : "new"),
    businessGoal: state.mappingIntent?.business_goal ?? state.mappingIntent?.target_outcome ?? null,
    sourceTables: selectedSources,
    targetTable: target,
    drivingTableId: state.drivingTableId,
    sourceAttributeGroups: state.sourceAttributeGroups,
    derivedSources: state.derivedSources,
    relationships: state.relationships,
    sourceFilterSql: state.sourceFilterSql,
    sourceQuerySql: state.sourceQuerySql,
    sourceGroupBySql: state.sourceGroupBySql,
    sourceOrderBySql: state.sourceOrderBySql,
    sourceFilterGroups: state.sourceFilterGroups,
    sourceQueryModifiers: state.sourceQueryModifiers,
    mappings: state.mappings,
    unassignedSqlExpressions: state.unassignedSqlExpressions,
    selectedMappingIds: state.selectedMappingIds,
    activeMappingId: state.activeMappingId,
    mappingSql: sql.mappingSql,
    authoredSqlSemanticKey: state.authoredSqlSemanticKey,
    unresolvedSourceTables: state.unresolvedSourceTables,
    mappingPreviewSql: sql.mappingPreviewSql,
    mappingSqlVariant: state.mappingSqlVariant,
    compiledMappingSql: includeCompiledSql ? state.compiledMappingSql : null,
    compiledMappingScriptSql: includeCompiledSql ? state.compiledMappingScriptSql : null,
    compiledMappingReady: includeCompiledSql && state.compiledMappingReady,
    compiledMappingPreviewSql: includeCompiledSql ? state.compiledMappingPreviewSql : null,
    compiledMappingContextHash: includeCompiledSql ? state.compiledMappingContextHash : null,
    semanticContextItems: state.semanticContextItems,
    sqlValidatedSignature: state.sqlValidatedSignature,
    sourceValidation: state.sourceValidation,
    validationValuesSignature: state.validationValuesSignature,
    mappingIntent: state.mappingIntent,
    semanticBundleId: options.semanticBundleId ?? state.semanticBundleId,
    semanticBundleLabel: state.semanticBundleLabel,
    semanticLevel: state.semanticLevel,
    semanticStatus: state.semanticStatus,
    semanticViewName: options.semanticViewName ?? state.semanticViewName,
    semanticLineage: state.semanticLineage,
    conversationHistory: includeConversation ? state.chatMessages : [],
    mappingArtifacts: state.pendingAiMappingReviews.map(review => ({ ...review })),
    autoMapOutcome: state.autoMapOutcome ?? (state.mappingSuggestions.length ? {
      provenance: "browser_recovered_proposals",
      project_id: state.activeProjectId,
      sttm_id: state.activeSttmId,
      proposals: state.mappingSuggestions,
    } : null),
    assistantMemory: includeConversation ? {
      owner_id: state.session ? String(state.session.user_id) : null,
      project_id: state.activeProjectId,
      sttm_id: state.activeSttmId,
      logical_conversation_id: state.agentLogicalConversationId,
    } : null,
    scopeType: options.scopeType,
    candidateAction: options.candidateAction,
    browsingContext: options.browsingContext,
  });
}

function stablePreparedContextValue(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map(stablePreparedContextValue).join(",")}]`;
  }
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${stablePreparedContextValue(record[key])}`)
      .join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
}

function compactPreparedContextHash(value: string): string {
  let hash = 2166136261;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return `wdep_${(hash >>> 0).toString(16).padStart(8, "0")}`;
}

export function preparedWorkspaceSnapshot(
  workspace: Record<string, unknown>,
): {
  workspace: Record<string, unknown>;
  dependencyHash: string;
} {
  const preparedWorkspace: Record<string, unknown> = {
    ...workspace,
    // Conversation narrative is checkpointed separately and must never
    // invalidate semantic/FIR context.
    conversation_history: [],
    assistant_memory: null,
    auto_map_outcome: null,
  };
  const filters = (preparedWorkspace.filters ?? {}) as Record<string, unknown>;
  // Compiled output cannot mask authored SQL or invalidate cached evidence. Each
  // representation has a separate dependency in prepared-context reuse.
  const sqlRepresentations = {
    authored: preparedWorkspace.raw_mapping_sql ?? null,
    legacyAuthored: preparedWorkspace.mapping_sql
      && preparedWorkspace.mapping_sql !== preparedWorkspace.compiled_mapping_sql
      ? preparedWorkspace.mapping_sql : null,
  };
  const dependency = {
    project_id: preparedWorkspace.project_id ?? null,
    sttm_id: preparedWorkspace.sttm_id ?? null,
    source_set_hash: preparedWorkspace.source_set_hash ?? null,
    derived_set_hash: preparedWorkspace.derived_set_hash ?? null,
    source_tables: preparedWorkspace.source_tables ?? [],
    target_table: preparedWorkspace.target_table ?? null,
    driving_table: preparedWorkspace.driving_table ?? null,
    driving_relation_id: preparedWorkspace.driving_relation_id ?? null,
    selected_columns_by_table: preparedWorkspace.selected_columns_by_table ?? {},
    derived_sources: preparedWorkspace.derived_sources ?? [],
    relationships: preparedWorkspace.relationships ?? [],
    relation_graph: preparedWorkspace.relation_graph ?? null,
    mapping_intent: preparedWorkspace.mapping_intent ?? null,
    mapping_rows: ((preparedWorkspace.mapping_rows ?? []) as Array<Record<string, unknown>>)
      .map(row => ({target_column: row.target_column, target_type: row.target_type ?? null})),
    filters: {
      filter_sql: filters.filter_sql ?? null,
      base_query_sql: filters.base_query_sql ?? null,
      group_by_sql: filters.group_by_sql ?? null,
      order_by_sql: filters.order_by_sql ?? null,
      query_modifiers: filters.query_modifiers ?? {},
      groups: filters.groups ?? [],
    },
    sql_representations: sqlRepresentations,
  };
  return {
    workspace: preparedWorkspace,
    dependencyHash: compactPreparedContextHash(
      stablePreparedContextValue(dependency),
    ),
  };
}

export type PersistedSttmBuilderSession = {
  autoMapOutcome?: Record<string, unknown> | null;
  sourceDatabases: DatabaseNode[];
  targetDatabases: DatabaseNode[];
  cacheMetadata?: CacheMetadata;
  sources: TableNode[];
  targets: TableNode[];
  sourceInfo: SourceTargetInfo;
  targetInfo: SourceTargetInfo;
  sourceAttributeGroups: ColumnGroup[];
  targetAttributeGroup: ColumnGroup | null;
  mappingSuggestions: MappingSuggestion[];
  chatMessages: ChatMessage[];
  assistantSignals: AssistantSignal[];
  assistantInferences: AssistantInferenceRecord[];
  assistantUnreadCount: number;
  firRecommendations?: FIRRecommendation[];
  firPrimaryQuestion?: FIRRecommendation | null;
  firRecommendationLoading?: boolean;
  firRecommendationCheckpoint?: string | null;
  firRecommendationContextKey?: string | null;
  mappingIntent: MappingIntent | null;
  agentThreadId: string | null;
  agentLogicalConversationId?: string | null;
  agentPhysicalThreadSegment?: number | null;
  agentParentMessageId: number | null;
  semanticBundleId: string | null;
  semanticBundleHash?: string | null;
  learningContextId?: string | null;
  learningContextHash?: string | null;
  workspaceContextId?: string | null;
  workspaceContextHash?: string | null;
  workspaceContextSnapshotHash?: string | null;
  workspaceContextPendingSnapshotHash?: string | null;
  workspaceContextStatus?: "idle" | "updating" | "ready" | "partial" | "failed";
  workspaceContextCacheStatus?: string | null;
  workspaceContextError?: string | null;
  semanticBundleLabel: string | null;
  semanticLevel: string | null;
  semanticStatus: string | null;
  semanticViewName: string | null;
  semanticContextSummary: Record<string, unknown> | null;
  semanticContextItems: SemanticContextItem[] | null;
  semanticLineage: Array<Record<string, unknown>>;
  semanticDatahubContext: Record<string, unknown> | null;
  datahubStatus: string | null;
  pendingDerivedSourceDraft: PendingDerivedSourceDraft | null;
  derivedSourceDraftRequested: boolean;
  drivingTableId: string | null;
  relationships: JoinConfig[];
  derivedSources: DerivedSource[];
  sourceFilterSql: string;
  sourceFilterGroups: RuleGroup[];
  sourceQuerySql: string;
  sourceGroupBySql: string;
  sourceOrderBySql: string;
  mappings: MappingState[];
  unassignedSqlExpressions?: MappingState[];
  sourceQueryModifiers?: Record<string, string>;
  selectedMappingIds: string[];
  mappingSql: string;
  authoredSqlSemanticKey?: string | null;
  compiledMappingScriptSql?: string;
  compiledMappingReady?: boolean;
  unresolvedSourceTables?: string[];
  mappingPreviewSql: string;
  mappingSqlVariant: "original" | "optimized" | null;
  compiledMappingSql: string;
  compiledMappingPreviewSql: string;
  compiledMappingContextHash: string | null;
  compiledMappingDisplayKey?: string | null;
  sqlValidatedSignature?: string | null;
  sourceValidation?: SourceValidation | null;
  validationValuesSignature?: string | null;
  isPreProcessModalOpen: boolean;
  activeMappingId: string | null;
  pendingAiMappingReviews: PendingAiMappingReview[];
  // Active STTM identity — persisted so the builder knows which STTM it's editing after refresh.
  activeSttmId: string | null;
  activeProjectId: string | null;
  activeSttmName: string | null;
  activeSttmDescription?: string | null;
  activeProjectName: string | null;
  activeSnapshotId?: string | null;
  sessionSavedAt: string | null;
};

const autoMapBatchesInitialized = createAction<{
  requestId?: string;
  totalCount: number;
}>("sttmBuilder/autoMapBatchesInitialized");

const autoMapBatchStarted = createAction<{
  requestId?: string;
  processingIds: string[];
  targetNames?: string[];
  targetBindings?: Record<string,string>;
  processedCount: number;
  totalCount: number;
}>("sttmBuilder/autoMapBatchStarted");

const autoMapBatchApplied = createAction<{
  requestId?: string;
  response: STTMBuilderEnvelopeResponse;
  completedMappingIds: string[];
  processedCount: number;
  totalCount: number;
  valuesRevision?: string;
  validationValuesSignature?: string;
}>("sttmBuilder/autoMapBatchApplied");

const autoMapBatchFailed = createAction<{
  requestId?: string;
  completedMappingIds: string[];
  processedCount: number;
  totalCount: number;
  errorMessage: string;
}>("sttmBuilder/autoMapBatchFailed");

function mergeDerivedSourceLists(
  existing: DerivedSource[],
  incoming: DerivedSource[],
): DerivedSource[] {
  const incomingById = new Map(incoming.map((source) => [source.id, source]));
  const existingIds = new Set(existing.map((source) => source.id));
  const workspaceIds = new Set(selectedDerivedRelations(existing).map(source => source.id));
  // Selected derived sources belong to the open workspace snapshot: a catalog
  // refresh must not rewrite their SQL, columns, or order, otherwise simply
  // opening a mapping looks like an edit. Unselected entries take the newer
  // catalog definition. Existing order is kept; new catalog entries append.
  const merged = existing.map((current) => {
    const catalog = incomingById.get(current.id);
    if (!catalog) return current;
    if (workspaceIds.has(current.id)) {
      // A legacy snapshot may lack the derived SQL; only then borrow it.
      // The catalog still owns the project shown in the library.
      const kept = current.sqlText?.trim() || current.physicalViewName?.trim() || current.definitionSourceId
        ? current
        : { ...catalog, ...current, sqlText: catalog.sqlText, physicalViewName: current.physicalViewName || catalog.physicalViewName };
      return { ...kept, projectId: kept.projectId || catalog.projectId || null };
    }
    return { ...catalog, isSelected: current.isSelected ?? catalog.isSelected ?? false };
  });
  const added = incoming
    .filter((source) => !existingIds.has(source.id))
    .map((source) => ({ ...source, isSelected: source.isSelected ?? false }));
  return [...merged, ...added];
}

function cloneRuleNode(node: RuleGroup | RuleCondition): RuleGroup | RuleCondition {
  if (node.type === "condition") {
    return { ...node };
  }
  return {
    ...node,
    children: node.children.map((child) => cloneRuleNode(child)) as Array<RuleGroup | RuleCondition>,
  };
}

function cloneRuleGroups(groups: RuleGroup[]) {
  return groups.map((group) => cloneRuleNode(group) as RuleGroup);
}

function extractAssistantDisplayText(
  response: STTMBuilderEnvelopeResponse,
  pendingReviews: PendingAiMappingReview[] = [],
): string {
  if (pendingReviews.length > 0) {
    return buildReviewSummary(response, pendingReviews);
  }

  const resolved = resolveAgentResponseParts(response);
  const artifact = resolved.artifact;
  const artifactAnswerText =
    artifact && typeof artifact.answer_text === "string" ? artifact.answer_text.trim() : "";
  const rootMessage = resolved.message;

  if (resolved.artifactType === "derived_source_draft" && artifact && typeof artifact === "object") {
    const sqlText =
      typeof artifact.sql_text === "string" ? artifact.sql_text.trim() : "";
    const sourceNameSuggestion =
      typeof artifact.source_name_suggestion === "string"
        ? artifact.source_name_suggestion.trim()
        : "";
    const semanticViewName =
      typeof artifact.semantic_view_name === "string"
        ? artifact.semantic_view_name.trim()
        : "";
    const previewRows = Array.isArray(artifact.preview_rows) ? artifact.preview_rows : [];
    const requestSummary =
      typeof artifact.request_summary === "string" ? artifact.request_summary.trim() : "";
    const detailText =
      artifactAnswerText ||
      (rootMessage.includes("{")
        ? rootMessage.slice(0, rootMessage.indexOf("{")).trim()
        : rootMessage);
    const lines = ["## Derived Source Draft"];

    if (requestSummary && !/```|^\s*(?:WITH|SELECT)\b/i.test(requestSummary)) {
      lines.push(`- **What I generated:** ${requestSummary}`);
    } else if (detailText && !looksLikeEmbeddedAgentEnvelope(detailText) && !/```|^\s*(?:WITH|SELECT)\b/im.test(detailText)) {
      lines.push(`- **What I generated:** ${detailText}`);
    }
    if (sourceNameSuggestion) {
      lines.push(`- **Suggested derived source name:** ${sourceNameSuggestion}`);
    }
    if (semanticViewName) {
      lines.push(`- **Semantic view used:** ${semanticViewName}`);
    }
    if (sqlText) {
      lines.push(`- **SQL shape:** ${previewRows.length > 0 ? `Validated with ${previewRows.length} preview row${previewRows.length === 1 ? "" : "s"}.` : "SQL draft is ready to review and save in the derived-source builder."}`);
      lines.push("- **Business use:** Reuse this curated source in the next mapping step with the joins, filters, and selected attributes already preserved.");
    }
    lines.push("Open it below to review the generated SQL, validate it, and save it through the existing derived-source flow.");
    return lines.join("\n");
  }

  if (resolved.artifactType === "analyst_answer" && artifact && typeof artifact === "object") {
    const sqlText = typeof artifact.sql_text === "string" ? artifact.sql_text.trim() : "";
    const previewRows = Array.isArray(artifact.preview_rows)
      ? artifact.preview_rows.filter(
          (row): row is Record<string, unknown> =>
            typeof row === "object" && row !== null && !Array.isArray(row),
        )
      : [];
    const lines = [
      artifactAnswerText || rootMessage || "## Query result",
    ];
    if (previewRows.length > 0) {
      const columns = Object.keys(previewRows[0]).slice(0, 8);
      const safeCell = (value: unknown) =>
        String(value ?? "")
          .replaceAll("|", "\\|")
          .replace(/\r?\n/g, " ")
          .slice(0, 160);
      lines.push(
        "",
        "### Sample results",
        `| ${columns.map(safeCell).join(" | ")} |`,
        `| ${columns.map(() => "---").join(" | ")} |`,
        ...previewRows
          .slice(0, 5)
          .map((row) => `| ${columns.map((column) => safeCell(row[column])).join(" | ")} |`),
      );
    }
    if (sqlText) {
      lines.push("", "### SQL used", "```sql", sqlText, "```");
    }
    return lines.join("\n");
  }

  const candidates = [artifactAnswerText, rootMessage].filter(Boolean);
  if (!candidates.length) return "Done.";

  const firstReadable = candidates.find(
    (candidate) => !looksLikeEmbeddedAgentEnvelope(candidate),
  );

  if (firstReadable) {
    return firstReadable;
  }

  if (resolved.artifactType === "transformation_rules") {
    return "I generated a transformation suggestion. Review it below and approve before I apply it.";
  }
  if (resolved.artifactType === "source_mapping") {
    return "I generated a mapping suggestion. Review it below and approve before I apply it.";
  }

  return "Done.";
}

const initialLoadState: BuilderLoadState = {
  initial: "idle",
  schemasByDb: {},
  tablesBySchema: {},
  attributes: "idle",
  relationships: "idle",
  autoMap: "idle",
  chat: "idle",
  derivedSources: "idle",
};

const initialErrorState: BuilderErrorState = {
  schemasByDb: {},
  tablesBySchema: {},
};

const STTM_ASSISTANT_WELCOME: ChatMessage = {
  id: "sttm-assistant-welcome",
  role: "assistant",
  content: "",
  options: [
    "Recommend the best derived sources for this selection",
    "Explain the selected table relationships",
    "Assess whether this selection is ready for mapping",
  ],
};

const LEGACY_ASSISTANT_WELCOME =
  "Hi! I'm your STTM AI Assistant. Ask me about mapping, tables, or next steps.";

function currentAssistantWelcome(): ChatMessage {
  return {
    ...STTM_ASSISTANT_WELCOME,
    options: [...(STTM_ASSISTANT_WELCOME.options ?? [])],
  };
}

function upgradeAssistantWelcome(messages: ChatMessage[]): ChatMessage[] {
  if (!messages.length) return [currentAssistantWelcome()];
  const next: ChatMessage[] = messages.map((message) => ({
    ...message,
    options: message.options ? [...message.options] : undefined,
  }));
  if (
    next[0]?.role === "assistant" &&
    (
      next[0].content.trim() === LEGACY_ASSISTANT_WELCOME
      || next[0].content.includes(
        "I can use the selected source and target semantics",
      )
    )
  ) {
    next[0] = currentAssistantWelcome();
  }
  return next;
}

const initialState: SttmBuilderState = {
  autoMapRun: null,
  sourceDatabases: [],
  targetDatabases: [],
  cacheMetadata: {
    databasesFetchedAt: null,
    derivedSourcesFetchedAt: null,
  },

  sources: [],
  targets: [],
  sourceInfo: { dbName: "", schemaName: "" },
  targetInfo: { dbName: "", schemaName: "" },

  sourceAttributeGroups: [],
  targetAttributeGroup: null,

  mappingSuggestions: [],
  mappingLoading: false,

  chatMessages: [currentAssistantWelcome()],
  chatLoading: false,
  assistantSignals: [],
  assistantInferences: [],
  assistantPreferences: {
    feedback_enabled: true,
    recommendations_enabled: true,
  },
  assistantUnreadCount: 0,
  firRecommendations: [],
  firPrimaryQuestion: null,
  firRecommendationLoading: false,
  firRecommendationCheckpoint: null,
  firRecommendationContextKey: null,
  mappingIntent: null,
  agentThreadId: null,
  agentLogicalConversationId: null,
  agentPhysicalThreadSegment: null,
  agentParentMessageId: null,
  semanticBundleId: null,
  semanticBundleHash: null,
  learningContextId: null,
  learningContextHash: null,
  workspaceContextId: null,
  workspaceContextHash: null,
  workspaceContextSnapshotHash: null,
  workspaceContextPendingSnapshotHash: null,
  workspaceContextStatus: "idle",
  workspaceContextCacheStatus: null,
  workspaceContextError: null,
  semanticBundleLabel: null,
  semanticLevel: null,
  semanticStatus: null,
  semanticViewName: null,
  semanticContextSummary: null,
  semanticContextItems: null,
  semanticLineage: [],
  semanticDatahubContext: null,
  datahubStatus: null,
  pendingDerivedSourceDraft: null,
  derivedSourceDraftRequested: false,

  session: null,

  loadState: initialLoadState,
  errorState: initialErrorState,

  drivingTableId: null,
  relationships: [],
  relationshipCandidates: [],
  derivedSources: [],

  sourceFilterSql: "",
  sourceFilterGroups: [],
  sourceQuerySql: "",
  sourceGroupBySql: "",
  sourceOrderBySql: "",

  mappings: [],
  unassignedSqlExpressions: [],
  selectedMappingIds: [],
  pendingManualEditSnapshots: {},
  autoMapBlockedByManualEdits: false,
  mappingSql: "",
  authoredSqlSemanticKey: null,
  unresolvedSourceTables: [],
  mappingPreviewSql: "",
  mappingSqlVariant: null,
  compiledMappingSql: "",
  compiledMappingScriptSql: "",
  compiledMappingReady: false,
  compiledMappingPreviewSql: "",
  compiledMappingContextHash: null,
  sqlValidatedSignature: null,
  sourceValidation: null,
  validationValuesSignature: null,
  isPreProcessModalOpen: false,
  activeMappingId: null,
  pendingAiMappingReviews: [],
  aiMappingReviewApplying: null,
  autoMapStatusMessage: null,
  autoMapProcessingIds: [],
  pendingSourceReconciliation: [],
  autoMapGroupingEnabled: false,

  activeSttmId: null,
  activeProjectId: null,
  activeSttmName: null,
  activeSttmDescription: null,
  activeProjectName: null,
  activeSnapshotId: null,
  sessionSavedAt: null,

  openSttmStatus: 'idle',
  openSttmTargetPage: null,
  openSttmErrorMessage: null,
  openSttmRequestId: null,
  attributePendingRequests: {},
  attributeErrors: {},
  attributeRequestIds: { source: null, target: null },
  relationshipRequestId: null,
};

export function autoMapRevisionHash(value: string): string {
  return Array.from(sha256(new TextEncoder().encode(value))).map(byte => byte.toString(16).padStart(2, "0")).join("");
}

export function autoMapTargetBindingId(table: string, column: string): string {
  const parts = (value: string) => {
    const normalized = normalizeTargetKey(value);
    if (!normalized || normalized.startsWith("!invalid:")) throw new Error("Invalid Auto-map target identifier.");
    return Array.from(normalized.matchAll(/"(?:""|[^"])+"|[A-Z_][A-Z0-9_$]*/g), match =>
      match[0].startsWith('"') ? match[0].slice(1,-1).replaceAll('""','"') : match[0]);
  };
  const leaf = parts(column);
  if (leaf.length !== 1) throw new Error("Expected one Auto-map target column.");
  return "tgt_" + autoMapRevisionHash(JSON.stringify([parts(table),leaf[0]])).slice(0,32);
}

export type AutoMapOptions = { action?: "complete" | "retry_unresolved" | "reeval_all"; mappingIds?: string[] };

export function autoMapHasDefinition(row: MappingState): boolean {
  return hasMappingDefinition(row);
}

export function autoMapScope(state: SttmBuilderState, options?: AutoMapOptions) {
  const all = (state.targetAttributeGroup?.columns ?? []).filter(column => column.name).map(column => String(column.name));
  const rows = state.mappings ?? [];
  const ids = options?.action === "reeval_all" || options?.action === "retry_unresolved" ? [] : options?.mappingIds ?? state.selectedMappingIds ?? [];
  if (ids.some(id => !rows.some(row => row.id === id))) throw new Error("Selected targets are stale; select current target rows again.");
  const requested = options?.action === "retry_unresolved"
    ? rows.filter(row => row.transformationClassification === "unresolved" || row.unmatchedReason).map(row => row.targetColumn)
    : ids.length ? rows.filter(row => ids.includes(row.id)).map(row => row.targetColumn) : all;
  const keys = all.map(normalizeTargetKey);
  const names = requested.map(name => all.find(candidate => normalizeTargetKey(candidate) === normalizeTargetKey(name)) ?? name);
  if (!names.length || names.some(name => !keys.includes(normalizeTargetKey(name)))
    || new Set(names.map(normalizeTargetKey)).size !== names.length || new Set(keys).size !== keys.length
    || rows.some((row,index) => rows.some((other,j) => j !== index && normalizeTargetKey(other.targetColumn) === normalizeTargetKey(row.targetColumn))))
    throw new Error("No valid current target scope is available for Auto-map.");
  // The visible no-checkbox action reevaluates every target. Preserve-only
  // completion/retry remain explicit compatibility operations.
  const reevaluateAll = options?.action === "reeval_all" || (!ids.length && options?.action == null);
  const existing = reevaluateAll || ids.length
    ? rows.filter(row => names.some(name => normalizeTargetKey(name) === normalizeTargetKey(row.targetColumn)) && autoMapHasDefinition(row)).map(row => row.targetColumn) : [];
  const mode = reevaluateAll ? "reeval_all" as const
    : existing.length ? "reeval_selected" as const : "preserve_and_complete" as const;
  return { names, existing, mode, explicitScope: reevaluateAll || ids.length > 0 || options?.action === "retry_unresolved" };
}

export function autoMapRetryPlan(state: SttmBuilderState, names: string[], valuesRevision: string) {
  const previous = autoMapRecord(autoMapRecord(state.autoMapOutcome)?.retry_context_by_target) ?? {};
  const blocked: string[] = [];
  const hints: Record<string, {outcome_code: string; action: string}> = {};
  const codes = new Set(["missing_business_input", "invalid_expression", "malformed_reference", "invalid_evidence_citation",
    "unknown_binding", "ambiguous_binding", "out_of_scope_binding", "unadmitted_binding", "source_not_examined",
    "required_evidence_unavailable", "required_evidence_budget_exceeded", "evidence_block_incomplete", "no_supported_mapping"]);
  const sharedRevision = autoMapRevisionHash(autoMapSharedInputs(state));
  for (const name of names) {
    const row = state.mappings.find(mapping => mapping.targetColumn === name);
    const record = autoMapRecord(previous[name]);
    const raw = typeof record?.outcome_code === "string" ? record.outcome_code : "no_supported_mapping";
    const code = codes.has(raw) ? raw : "no_supported_mapping";
    if (code === "missing_business_input" && row && record?.shared_revision === sharedRevision
        && record?.values_revision === valuesRevision
        && record?.row_revision === autoMapRevisionHash(autoMapInputSignature(row))) {
      blocked.push(name); continue;
    }
    hints[name] = {outcome_code: code, action: code === "missing_business_input" ? "check_business_input"
      : ["invalid_expression", "malformed_reference", "unknown_binding", "ambiguous_binding", "out_of_scope_binding", "invalid_evidence_citation"].includes(code)
        ? "repair" : code === "no_supported_mapping" ? "reassess" : "retrieve"};
  }
  return {names: names.filter(name => !blocked.includes(name)), blocked, hints};
}

export function autoMapTargetOutcomeCodes(response: STTMBuilderEnvelopeResponse): Record<string, string> {
  const meta = autoMapRecord(response.meta) ?? {};
  const batches = Array.isArray(meta.auto_map_retrieval_batches) ? meta.auto_map_retrieval_batches : [];
  const all = [autoMapRecord(meta.auto_map_retrieval), ...batches.map(batch => autoMapRecord(batch))];
  const result: Record<string, string> = {};
  for (const batch of all) for (const item of Array.isArray(batch?.targets) ? batch.targets : []) {
    const target = autoMapRecord(item);
    if (typeof target?.target === "string" && typeof target?.outcome_code === "string") result[target.target] = target.outcome_code;
  }
  const ruleBatches = Array.isArray(meta.transformation_stage_batches) ? meta.transformation_stage_batches : [];
  for (const stage of [meta.transformation_stage, ...ruleBatches]) {
    const ruleOutcomes = autoMapRecord(autoMapRecord(stage)?.target_outcomes);
    for (const [target, code] of Object.entries(ruleOutcomes ?? {})) if (typeof code === "string") result[target] = code;
  }
  return result;
}

export function autoMapSourceInputs(state: SttmBuilderState): string {
  const derivedIds = new Set((state.derivedSources ?? []).filter(source => source.isSelected).map(source => source.id));
  const pending = [...derivedIds];
  while (pending.length) {
    const id = pending.pop();
    const source = (state.derivedSources ?? []).find(item => item.id === id);
    for (const parent of source?.parentDerivedSourceIds ?? source?.derivedSourceIds ?? []) {
      if (!derivedIds.has(parent)) { derivedIds.add(parent); pending.push(parent); }
    }
  }
  return stablePreparedContextValue({
    project: state.activeProjectId, sttm: state.activeSttmId,
    sources: (state.sources ?? []).filter(source => source.isSelected).map(source => source.tableId?.startsWith("sql-instance:") ? `${source.tableId}:${source.qualifiedName}` : source.qualifiedName).sort(),
    target: (state.targets ?? []).filter(target => target.isSelected).map(target => target.qualifiedName),
    // Loaded catalog/count metadata is evidence, not an authored selection.
    targetColumns: state.targetAttributeGroup?.columns.map(column => ({name: column.name, type: column.type})),
    derived: (state.derivedSources ?? []).filter(source => derivedIds.has(source.id)).map(source => ({
      id: source.id, sql: source.sqlText, definition: source.definitionSql, scope: source.queryScope,
      selectedColumns: source.selectedColumnsByTable, view: source.physicalViewName,
    })), joins: state.relationships, driver: state.drivingTableId,
    authoredSql: state.mappingSql === state.compiledMappingSql ? null : state.mappingSql, sourceSql: state.sourceQuerySql,
    filter: state.sourceFilterSql, groups: state.sourceFilterGroups, groupSql: state.sourceGroupBySql,
    orderSql: state.sourceOrderBySql, modifiers: state.sourceQueryModifiers, mappingIntent: state.mappingIntent,
  });
}

export function autoMapSharedInputs(state: SttmBuilderState): string {
  return autoMapSourceInputs(state);
}

export function autoMapInputsMatch(state: SttmBuilderState): boolean {
  return !state.autoMapRun?.sharedInputs || state.autoMapRun.sharedInputs === autoMapSharedInputs(state);
}

export function autoMapValuesSignature(values: unknown[]): string {
  return firmValuesSignature(values as Array<Record<string, unknown>>);
}

function autoMapReviewIsApplicable(mapping: MappingState, review: PendingAiMappingReview): boolean {
  if (review.transformationClassification === "unresolved") return false;
  const proposed = {...mapping};
  return applyMappingSuggestion(proposed, review);
}

function autoMapReviewFromRun(state: SttmBuilderState, mapping: MappingState, review: PendingAiMappingReview): PendingAiMappingReview | null {
  const run = state.autoMapRun;
  const original = run?.baseline[mapping.id];
  if (!run || !original || run.manualEditsDuringRun?.includes(mapping.id)) return null;
  const signature = autoMapInputSignature(original);
  if (signature !== autoMapInputSignature(mapping)) return null;
  return {...review, autoMapInputSignature: autoMapRevisionHash(signature),
    autoMapRevisionOrigin: "run-start-v1", autoMapRunId: run.requestId,
    autoMapSharedRevision: autoMapRevisionHash(autoMapSharedInputs(state)), autoMapValuesRevision: run.valuesRevision};
}

function autoMapReviewIsCurrent(state: SttmBuilderState, mapping: MappingState, review: PendingAiMappingReview): boolean {
  // V7 could stamp the post-edit row. Those old proofs cannot be repaired by
  // signing today's row: regenerate the proposal from a new frozen run.
  if (review.autoMapSharedRevision && (review.autoMapRevisionOrigin !== "run-start-v1" || !review.autoMapInputSignature || !review.autoMapRunId)) return false;
  if (state.autoMapRun?.manualEditsDuringRun?.includes(mapping.id)) return false;
  return (!review.autoMapInputSignature || review.autoMapInputSignature === autoMapRevisionHash(autoMapInputSignature(mapping)))
    && (!review.autoMapSharedRevision || review.autoMapSharedRevision === autoMapRevisionHash(autoMapSharedInputs(state)));
}

function autoMapInputSignature(mapping: MappingState): string {
  return JSON.stringify([
    mapping.id, mapping.targetColumn, mapping.targetType, mapping.targetOrdinal,
    mapping.sourceColumn, mapping.sourceType, mapping.sourceColumns,
    mapping.mappingMode, mapping.constantValue, mapping.attributeName,
    mapping.expression, mapping.rule, mapping.nlRule, mapping.loadOrder,
    mapping.description, mapping.descriptionEdited, mapping.sourceDependencies, mapping.valueBindingIds,
  ]);
}

function autoMapRowIsEdited(state: SttmBuilderState, mapping: MappingState): boolean {
  const expected = state.autoMapRun?.expectedInputs[mapping.id];
  return Boolean(state.autoMapRun?.manualEditsDuringRun?.includes(mapping.id)
    || mapping.manuallySaved || mapping.manuallyEditedAfterAutoMap
    || state.pendingManualEditSnapshots[mapping.id]
    || (expected !== undefined && expected !== autoMapInputSignature(mapping)));
}

function restoreAutoMapStatus(state: SttmBuilderState, mapping: MappingState, definitionPreserved?: boolean) {
  if (state.autoMapRun?.manualEditsDuringRun?.includes(mapping.id)) {
    if (mapping.status === "PROCESSING") mapping.status = "UNMAPPED";
    return;
  }
  if (autoMapRowIsEdited(state, mapping)) return;
  const run = state.autoMapRun;
  const baseline = run?.baseline[mapping.id];
  // Older partials can restore MAPPED before terminal diagnostics arrive.
  // Correct only this run's untouched baseline, never an applied or edited row.
  const correctUnprovenBaseline = definitionPreserved === false && run && baseline
    && isCurrentAutoMapRun(state, run.requestId)
    && autoMapInputSignature(mapping) === autoMapInputSignature(baseline);
  if (mapping.status !== "PROCESSING" && !correctUnprovenBaseline) return;
  const baselineStatus = baseline?.status;
  mapping.status = rowMappingStatus({...mapping, status: baselineStatus ?? "UNMAPPED"}, selectionValidationSignature(state));
}

function isCurrentAutoMapRun(state: SttmBuilderState, requestId: string): boolean {
  return state.autoMapRun?.requestId === requestId
    && state.autoMapRun.sttmId === state.activeSttmId
    && state.autoMapRun.projectId === state.activeProjectId;
}

function applyAutoMapResponseToState(
  state: SttmBuilderState,
  response: STTMBuilderEnvelopeResponse,
) {
  if (response.error || response.data?.status === "failed") return;
  if (!autoMapInputsMatch(state)) {
    state.errorState.autoMap = "Auto-map results were held because shared SQL, sources, joins, filters, or semantics changed. Run again using the current inputs.";
    return;
  }
  const result = response.result;
  const mappings = result && "mappings" in result ? result.mappings : {};
  const draftPolicy = "draft-caps-v1";
  const draftResults = Object.values(mappings).some(value => Array.isArray(value?.candidates) && value.candidates.length > 0)
    || response.meta?.automap_sheet_candidates_v1 === true || response.meta?.automap_scoring_policy_version != null;
  if (response.meta?.results_applicable === false || (draftResults && (
    response.meta?.automap_scoring_policy_version !== draftPolicy || response.meta?.automap_draft_validation !== draftPolicy
    || Object.values(mappings).some(value => value?.candidates != null && (!Array.isArray(value.candidates)
      || value.candidates.some(candidate => candidate?.scoring_policy_version !== draftPolicy)))))) {
    state.errorState.autoMap = "Historical or incompatible draft results were held. Run Auto-map again using the current inputs.";
    return;
  }
  state.semanticBundleId = response.data?.semantic_refresh_status?.bundle_id ?? state.semanticBundleId;
  state.semanticBundleLabel =
    (response.data?.semantic_refresh_status?.bundle_label as string | undefined) ??
    (typeof response.data?.artifact?.summary === "object" &&
    response.data?.artifact?.summary &&
    "bundle_label" in response.data.artifact.summary
      ? (response.data.artifact.summary.bundle_label as string | null)
      : state.semanticBundleLabel);
  state.semanticLevel = response.data?.semantic_level_achieved ?? state.semanticLevel;
  state.semanticStatus = response.data?.semantic_refresh_status?.status ?? state.semanticStatus;
  state.semanticViewName = extractSemanticViewNameFromStatus(
    response.data?.semantic_refresh_status as Record<string, unknown> | undefined,
    state.semanticViewName,
  );
  state.semanticContextSummary =
    response.data?.artifact_type === "semantic_context"
      ? (response.data?.artifact as Record<string, unknown> | null) ?? state.semanticContextSummary
      : state.semanticContextSummary;
  state.semanticContextItems =
    normalizeSemanticContextItems(
      response.context?.semantic_context as Array<Record<string, unknown>> | undefined,
    ) ?? state.semanticContextItems;
  state.semanticLineage = Array.isArray(response.context?.derived_source_lineage)
    ? response.context.derived_source_lineage
    : state.semanticLineage;
  state.semanticDatahubContext =
    (response.context?.datahub_context as Record<string, unknown> | null | undefined) ??
    state.semanticDatahubContext;

  const bindings = autoMapRecord(autoMapRecord(response.meta)?.auto_map_target_bindings);
  if (bindings && Object.keys(bindings).length && state.autoMapRun?.targetBindings) {
    for (const [name,binding] of Object.entries(bindings)) {
      const requested = Object.entries(state.autoMapRun.targetBindings).filter(([target]) => normalizeTargetKey(target) === normalizeTargetKey(name));
      if (requested.length !== 1 || requested[0][1] !== binding) return;
    }
    for (const name of Object.keys(mappings)) if (typeof bindings[name] !== "string") return;
  }
  const entries = Object.entries(mappings as Record<
    string,
    {
      candidates?: AutoMapCandidate[];
      draft_candidate_id?: string | null;
      suggestions?: AutoMapSuggestion[];
      source_attributes?: string[];
      confidence_score?: number;
      confidence_reason?: string | null;
      candidate_source_attributes?: string[];
      unmatched_reason?: string | null;
      preprocessing_rule?: string | null;
      preprocessing_rule_type?: string | null;
      preprocessing_nl_rule?: string | null;
      processing_order?: number | null;
      description?: string | null;
      used_inference_ids?: string[];
      used_recommendation_ids?: string[];
      used_learning_ids?: string[];
      mapping_mode?: "source" | "constant" | "attribute";
      constant_value?: string | null;
      attribute_name?: string | null;
      source_dependencies?: string[];
      value_binding_ids?: string[];
      transformation_classification?: string | null;
      precedent_decision?: string | null;
      precedent_mapping_id?: string | null;
      override_evidence?: string[];
    }
  >).filter(([target]) => state.mappings.some(row => {
    const key = normalizeTargetKey(target);
    return key === normalizeTargetKey(row.targetColumn)
      || Boolean(state.targetAttributeGroup?.qualifiedName
        && key === normalizeTargetKey(`${state.targetAttributeGroup.qualifiedName}.${row.targetColumn}`));
  }));
  const preservation = extractAutoMapPreservation(response);
  const isPreserved = (target: string) => preservation?.targets.some((name) =>
    targetKeyVariants(name).has(normalizeTargetKey(target)),
  ) ?? false;
  const preservedDiagnostic = (target: string) => preservation?.diagnostics.find((item) =>
    typeof item.target_attribute === "string"
    && targetKeyVariants(item.target_attribute).has(normalizeTargetKey(target)));
  const responseReview = extractAutoMappingReview(response);
  const evidenceReviews = autoMapRecord(response.meta)?.automap_evidence_review_only_targets;
  const evidenceRequiresReview = (target: string) => Array.isArray(evidenceReviews)
    && evidenceReviews.some(name => typeof name === "string" && targetKeyVariants(name).has(normalizeTargetKey(target)));
  const isBaselineProposal = (target: string) => {
    if (!isPreserved(target)) return false;
    const diagnostic = preservedDiagnostic(target);
    if (diagnostic?.status === "definition_preserved") return false;
    return diagnostic?.status === "pending" || responseReview?.recommendations.some((item) =>
      autoMapRecord(item)?.category === "baseline_proposal"
      && typeof item.target_attribute === "string" && targetKeyVariants(item.target_attribute).has(normalizeTargetKey(target)),
    ) === true;
  };
  const proposalReviews = buildPendingAiMappingReviews(
    state.mappings,
    [],
    null,
    response,
  ).filter((review) => {
    const mapping = state.mappings.find(row => row.id === review.mappingId);
    if (!mapping || !autoMapReviewIsApplicable(mapping, review)) return false;
    if (state.autoMapRun?.reevaluateTargets?.some(name => normalizeTargetKey(name) === normalizeTargetKey(review.targetColumn)) || evidenceRequiresReview(review.targetColumn)) return true;
    if (!isPreserved(review.targetColumn)) return review.precedentDecision === "override_precedent";
    if (!isBaselineProposal(review.targetColumn)) return false;
    const row = state.mappings.find((mapping) => mapping.id === review.mappingId);
    if (!row) return false;
    const proposal = { ...row };
    return applyMappingSuggestion(proposal, review);
  });

  const nativeMeta = autoMapRecord(response.meta);
  const checkpointTargets = nativeMeta?.auto_map_native_provisional === true && Array.isArray(nativeMeta.auto_map_native_checkpoint_targets)
    ? nativeMeta.auto_map_native_checkpoint_targets.filter((name): name is string => typeof name === "string") : null;
  for (const [target, val] of entries) {
    if (checkpointTargets && !checkpointTargets.some(name => normalizeTargetKey(name) === normalizeTargetKey(target))) continue;
    if (state.autoMapRun?.targetNames && !state.autoMapRun.targetNames.some(name => targetKeyVariants(name).has(normalizeTargetKey(target)))) continue;
    const row = state.mappings.find((mapping) => targetKeyVariants(target).has(normalizeTargetKey(mapping.targetColumn)));
    if (isPreserved(row?.targetColumn ?? target) && !isBaselineProposal(row?.targetColumn ?? target)) continue;
    const existing = state.mappingSuggestions.find(
      (item) => normalizeTargetKey(item.targetAttribute) === normalizeTargetKey(target),
    );
    const nextSuggestion = {
      targetAttribute: target,
      sourceAttributes: val?.source_attributes ?? [],
      confidenceScore: val?.confidence_score ?? 0,
      confidenceReason: val?.confidence_reason ?? null,
      candidateSourceAttributes: val?.candidate_source_attributes ?? [],
      unmatchedReason: val?.unmatched_reason ?? null,
      preprocessingRule: val?.preprocessing_rule ?? null,
      preprocessingRuleType: val?.preprocessing_rule_type ?? null,
      preprocessingNlRule: val?.preprocessing_nl_rule ?? null,
      processingOrder: val?.processing_order ?? null,
      description: val?.description ?? null,
      usedInferenceIds: val?.used_inference_ids ?? [],
      usedRecommendationIds: val?.used_recommendation_ids ?? [],
      usedLearningIds: val?.used_learning_ids ?? [],
      mappingMode: val?.mapping_mode ?? "source",
      constantValue: val?.constant_value ?? null,
      attributeName: val?.attribute_name ?? null,
      sourceDependencies: val?.source_dependencies ?? val?.source_attributes ?? [],
      valueBindingIds: val?.value_binding_ids ?? [],
      transformationClassification: val?.transformation_classification ?? null,
      precedentDecision: val?.precedent_decision ?? null,
      precedentMappingId: val?.precedent_mapping_id ?? null,
      overrideEvidence: val?.override_evidence ?? [],
    };
    if (existing) {
      Object.assign(existing, nextSuggestion);
    } else {
      state.mappingSuggestions.push(nextSuggestion);
    }
  }

  const failedTargets = new Set((response.warnings ?? [])
    .filter((warning) => warning.code === "AUTO_MAPPING_BATCH_FAILED" && warning.field)
    .flatMap((warning) => [...targetKeyVariants(warning.field!)]));
  for (const mapping of state.mappings) {
    if (checkpointTargets && !checkpointTargets.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn))) continue;
    // Model progress cannot erase a saved manual decision or an edit made
    // while this request was running. Suggestions remain available for review.
    if (state.autoMapRun?.targetNames && !state.autoMapRun.targetNames.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn))) continue;
    if (failedTargets.has(normalizeTargetKey(mapping.targetColumn))) {
      const generationId = state.autoMapRun?.requestId ?? response.request_id;
      // Record a terminal unfinished outcome, while retaining any successful
      // receipt already applied for this generation.
      if (draftResults && generationId && !(mapping.aiGeneration?.generationId === generationId && mapping.aiGeneration.supportedProposal)) {
        mapping.aiGeneration = {generationId, supportedProposal: false, outcome: "unsupported"};
      }
      restoreAutoMapStatus(state, mapping);
      continue;
    }
    const rowResult = entries.find(([target]) => targetKeyVariants(target).has(normalizeTargetKey(mapping.targetColumn)))?.[1];
    if (rowResult && ((Array.isArray(rowResult.candidates) && rowResult.candidates.length > 0)
      || response.meta?.automap_sheet_candidates_v1 === true)) {
      const expected = state.autoMapRun?.expectedInputs[mapping.id];
      const heldForEdits = Boolean(state.autoMapRun?.manualEditsDuringRun?.includes(mapping.id)
        || state.pendingManualEditSnapshots[mapping.id]
        || (expected !== undefined && expected !== autoMapInputSignature(mapping)));
      const original = state.autoMapRun?.baseline[mapping.id] ?? mapping;
      // A fresh button run explicitly authorizes replacing saved definitions.
      // Only edits made after its baseline was captured hold the returned draft.
      const explicitRegeneration = Boolean(state.autoMapRun?.targetNames?.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn)));
      const protectedDefinition = heldForEdits || (!explicitRegeneration && Boolean(original.manuallySaved || original.manuallyEditedAfterAutoMap
        || original.aiReviewStatus === "confirmed" || original.aiReviewStatus === "edited"
        || mapping.manuallySaved || mapping.manuallyEditedAfterAutoMap
        || mapping.aiReviewStatus === "confirmed" || mapping.aiReviewStatus === "edited"
        || (autoMapHasDefinition(original) && original.aiReviewStatus !== "unreviewed")));
      const generationId = state.autoMapRun?.requestId ?? response.request_id;
      const historical = (mapping.aiCandidates ?? []).filter(candidate => !candidatePolicyCompatible(candidate));
      const incoming = rankedRowCandidates(rowResult.candidates ?? []);
      const fresh = incoming.length || mapping.aiGeneration?.generationId !== generationId ? incoming
        : rankedRowCandidates((mapping.aiCandidates ?? []).filter(candidatePolicyCompatible));
      mapping.aiCandidates = [...fresh, ...historical];
      mapping.aiSuggestions = rowResult.suggestions ?? [];
      mapping.candidateSourceColumns = [];
      state.pendingAiMappingReviews = state.pendingAiMappingReviews.filter(review => review.mappingId !== mapping.id);
      // Backend draft selection is independent of the legacy valid-only choice.
      const selected = fresh.find(candidate => concreteCandidate(candidate) && candidatePolicyCompatible(candidate));
      mapping.aiGeneration = generationId ? {generationId, supportedProposal: Boolean(selected), outcome: protectedDefinition ? "held"
        : !selected ? "unsupported" : definitionKey(original, reviewCatalog(state.sources, state.derivedSources)) === definitionKey(selected, reviewCatalog(state.sources, state.derivedSources))
          ? "unchanged" : autoMapHasDefinition(original) ? "replaced" : "applied",
        validationStatus: selected && !protectedDefinition ? selected.validation_status : null} : null;
      if (protectedDefinition) {
        const diagnostic = preservedDiagnostic(mapping.targetColumn);
        restoreAutoMapStatus(state, mapping, diagnostic ? diagnostic.status === "definition_preserved" : undefined);
      } else if (selected) {
        const undo = explicitRegeneration ? aiUndoSnapshot(original) : mapping.aiUndoSnapshot ?? aiUndoSnapshot(original);
        Object.assign(mapping, candidateRowUpdates(selected), {aiUndoSnapshot: undo});
        if (selected.validation_status === "invalid") {
          mapping.validation = validatedRow(mapping, selectionValidationSignature(state), "failed", mapping.unmatchedReason ?? undefined, "generation");
        }
        state.compiledMappingReady = false;
        state.compiledMappingContextHash = null;
      } else {
        if (hasMappingDefinition(mapping)) {
          restoreAutoMapStatus(state, mapping);
        } else {
          mapping.selectedAiCandidateId = null;
          mapping.status = "UNMAPPED";
          mapping.transformationClassification = "unresolved";
          mapping.unmatchedReason = rowResult.unmatched_reason || "No concrete draft was returned.";
        }
      }
      if (state.autoMapRun && !heldForEdits) state.autoMapRun.expectedInputs[mapping.id] = autoMapInputSignature(mapping);
      continue;
    }
    const reevaluate = state.autoMapRun?.reevaluateTargets?.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn)) || evidenceRequiresReview(mapping.targetColumn);
    if (isPreserved(mapping.targetColumn) || reevaluate) {
      // Reference AttributeMapping values cannot represent the authored query.
      // Even an unproven baseline remains unchanged; a proposal is review-only.
      const proposal = proposalReviews.find(item => item.mappingId === mapping.id);
      const review = proposal ? autoMapReviewFromRun(state, mapping, proposal) : null;
      if (review) {
        const index = state.pendingAiMappingReviews.findIndex((item) => item.mappingId === mapping.id);
        if (index >= 0) state.pendingAiMappingReviews[index] = review;
        else state.pendingAiMappingReviews.push(review);
      }
      const diagnostic = preservedDiagnostic(mapping.targetColumn);
      const reevaluatingDefinition = diagnostic?.reevaluate === true
        || state.autoMapRun?.reevaluateTargets?.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn));
      restoreAutoMapStatus(state, mapping, reevaluatingDefinition ? undefined : diagnostic
        ? diagnostic.status === "definition_preserved"
        : isBaselineProposal(mapping.targetColumn) ? false : undefined);
      continue;
    }
    if (autoMapRowIsEdited(state, mapping)) continue;
    // Infrastructure failure is not a model decision to remove an existing mapping.
    if (failedTargets.has(normalizeTargetKey(mapping.targetColumn))) {
      restoreAutoMapStatus(state, mapping);
      continue;
    }
    const match = entries.find(([target]) =>
      targetKeyVariants(target).has(normalizeTargetKey(mapping.targetColumn)),
    );
    if (!match) continue;
    const [, val] = match;
    if (val?.precedent_decision === "override_precedent") {
      const proposal = proposalReviews.find(item => item.mappingId === mapping.id);
      const review = proposal ? autoMapReviewFromRun(state, mapping, proposal) : null;
      if (review) {
        const existingIndex = state.pendingAiMappingReviews.findIndex(
          (item) => item.mappingId === review.mappingId,
        );
        if (existingIndex >= 0) {
          state.pendingAiMappingReviews[existingIndex] = review;
        } else {
          state.pendingAiMappingReviews.push(review);
        }
      }
      restoreAutoMapStatus(state, mapping);
      continue;
    }
    const proposedMapping = { ...mapping };
    const applicable = applyMappingSuggestion(proposedMapping, {
      sourceAttributes: val?.source_attributes ?? [],
      confidenceScore: val?.confidence_score ?? 0,
      confidenceReason: val?.confidence_reason ?? null,
      candidateSourceAttributes: val?.candidate_source_attributes ?? [],
      unmatchedReason: val?.unmatched_reason ?? null,
      preprocessingRule: val?.preprocessing_rule ?? null,
      preprocessingRuleType: val?.preprocessing_rule_type ?? null,
      preprocessingNlRule: val?.preprocessing_nl_rule ?? null,
      processingOrder: val?.processing_order ?? null,
      description: val?.description ?? null,
      usedInferenceIds: val?.used_inference_ids ?? [],
      usedRecommendationIds: val?.used_recommendation_ids ?? [],
      usedLearningIds: val?.used_learning_ids ?? [],
      mappingMode: val?.mapping_mode ?? "source",
      constantValue: val?.constant_value ?? null,
      attributeName: val?.attribute_name ?? null,
      sourceDependencies: val?.source_dependencies ?? val?.source_attributes ?? [],
      valueBindingIds: val?.value_binding_ids ?? [],
      transformationClassification: val?.transformation_classification ?? null,
      precedentDecision: val?.precedent_decision ?? null,
      precedentMappingId: val?.precedent_mapping_id ?? null,
      overrideEvidence: val?.override_evidence ?? [],
    });
    if (!applicable) {
      // An unresolved proposal is not an instruction to delete imported inputs.
      // Retain them for repair, but do not claim their validity from MAPPED alone.
      mapping.status = rowMappingStatus(mapping);
      mapping.unmatchedReason = proposedMapping.unmatchedReason;
      mapping.candidateSourceColumns = proposedMapping.candidateSourceColumns;
      mapping.confidenceScore = proposedMapping.confidenceScore;
      mapping.confidenceReason = proposedMapping.confidenceReason;
      mapping.transformationClassification = "unresolved";
    } else {
      Object.assign(mapping, proposedMapping);
    }
    if (state.autoMapRun) state.autoMapRun.expectedInputs[mapping.id] = autoMapInputSignature(mapping);
  }

  if (state.autoMapRun) {
    state.autoMapRun.sharedInputs = autoMapSharedInputs(state);
    if (typeof nativeMeta?.auto_map_native_checkpoint_token === "string") {
      state.autoMapRun.deliveryTrace = [...(state.autoMapRun.deliveryTrace ?? []),
        {stage: "ui_applied", at: Date.now(), checkpoint: nativeMeta.auto_map_native_checkpoint_token}].slice(-64);
    }
  }
  // Batch-level agent prose is not an authoritative completion summary and can
  // contradict the merged terminal review (for example, one batch saying “all
  // mapped” while another remains unresolved). runAutoMap.fulfilled emits the
  // single merged review after every adaptive batch has completed.
}

function applyAssistantSignalsData(
  state: SttmBuilderState,
  payload: {
    settings: AssistantPreferenceState;
    signals: AssistantSignal[];
    inferences: AssistantInferenceRecord[];
    unread_count: number;
    mapping_intent?: MappingIntent | null;
  },
) {
  state.assistantPreferences = payload.settings;
  state.assistantSignals = payload.signals;
  state.assistantInferences = payload.inferences;
  state.assistantUnreadCount = payload.unread_count;
  // Merge so a refreshed intent never drops the source CRM or logical target.
  state.mappingIntent = payload.mapping_intent
    ? { ...(state.mappingIntent ?? {}), ...payload.mapping_intent,
        source_system_key: payload.mapping_intent.source_system_key ?? state.mappingIntent?.source_system_key ?? null,
        logical_target_key: payload.mapping_intent.logical_target_key ?? state.mappingIntent?.logical_target_key ?? null }
    : state.mappingIntent;
}

// ─── async thunks ──────────────────────────────────────────────────

/** Fetch database list (+ session). Cached: won't refetch if data is fresh (< 5 minutes old). */
export const fetchDatabases = createAsyncThunk(
  "sttmBuilder/fetchDatabases",
  async (_, { rejectWithValue }) => {
    try {
      const [databases, userSession] = await Promise.all([
        dbService.getExplorerData(),
        authService.getSession().catch(() => null),
      ]);
      return { databases, session: userSession, fetchedAt: new Date().toISOString() };
    } catch (err) {
      return rejectWithValue(getErrorMessage(err, "Unable to load databases."));
    }
  },
  {
    condition: (_, { getState }) => {
      const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
      // Skip if currently loading
      if (state.loadState.initial === "loading") return false;
      // Skip if data is fresh (less than 5 minutes old)
      if (state.loadState.initial === "success" && isCacheFresh(state.cacheMetadata.databasesFetchedAt)) {
        return false;
      }
      return true;
    },
  }
);

/** Fetch schemas for a specific database. Cached per db via schemasLoaded flag. */
export const fetchSchemas = createAsyncThunk(
  "sttmBuilder/fetchSchemas",
  async (
    { type, dbId }: { type: "source" | "target"; dbId: string },
    { rejectWithValue }
  ) => {
    try {
      const schemas = await dbService.getDatabaseSchemas(dbId);
      return { type, dbId, schemas };
    } catch (err) {
      return rejectWithValue({
        type,
        dbId,
        message: getErrorMessage(err, "Unable to load schemas."),
      });
    }
  },
  {
    condition: ({ type, dbId }, { getState }) => {
      const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
      const branch = type === "source" ? state.sourceDatabases : state.targetDatabases;
      const db = branch.find((d) => d.dbId === dbId);
      // Skip if already loaded or currently loading
      if (db?.schemasLoaded) return false;
      const key = `${type}:${dbId}`;
      if (state.loadState.schemasByDb[key] === "loading") return false;
      return true;
    },
  }
);

/** Fetch tables for a schema. Populates the flat sources/targets list. Cached per schema. */
export const fetchTables = createAsyncThunk(
  "sttmBuilder/fetchTables",
  async (
    { type, dbId, schemaId }: { type: "source" | "target"; dbId: string; schemaId: string },
    { getState, rejectWithValue }
  ) => {
    const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
    const branch = type === "source" ? state.sourceDatabases : state.targetDatabases;
    const db = branch.find((d) => d.dbId === dbId);
    const schema = db?.schemas.find((s) => s.schemaId === schemaId);
    if (schema?.tablesLoaded) {
      // Already cached — just return the existing tables so reducer can set them as sources/targets
      return { type, dbId, schemaId, tables: null, cached: true };
    }

    const [databaseName, schemaName] = schemaId.split(":", 2);
    try {
      const tables = await dbService.getSchemaTables(databaseName, schemaName);
      return { type, dbId, schemaId, tables, cached: false };
    } catch (err) {
      return rejectWithValue({
        type,
        schemaId,
        message: getErrorMessage(err, "Unable to load tables."),
      });
    }
  }
);

export const fetchSelectedTableCounts = createAsyncThunk(
  'sttmBuilder/fetchSelectedTableCounts',
  async (qualifiedNames: string[], {getState}) => {
    const sttmId = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder.activeSttmId;
    const schemas = new Map<string, {database: string; schema: string}>();
    qualifiedNames.forEach(name => { const ref = qualifiedTableRefOrNull(name); if (ref) schemas.set(`${ref.database}.${ref.schema}`, ref); });
    const counts: Array<{name: string; rows: string; columns: number}> = [];
    const pending = [...schemas.values()]; let next = 0;
    await Promise.all(Array.from({length: Math.min(2, pending.length)}, async () => {
      while (next < pending.length) {
        const ref = pending[next++];
        try {
          const tables = await dbService.getSchemaTables(ref.database, ref.schema);
          tables.forEach(table => counts.push({name: `${ref.database}.${ref.schema}.${table.table_name}`, rows: table.row_count == null ? '--' : String(table.row_count), columns: table.column_count ?? 0}));
        } catch (error) { console.warn('Catalog counts unavailable', {schema: ref.schema, error}); }
      }
    }));
    return {sttmId, counts};
  },
);

/** Fetch attributes/columns for selected source tables. */
export const fetchAttributes = createAsyncThunk(
  "sttmBuilder/fetchAttributes",
  async (
    { qualifiedNames, side }: { qualifiedNames: string[]; side: "source" | "target" },
    { getState, rejectWithValue, dispatch }
  ) => {
    const sttmId = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder.activeSttmId;
    if (!qualifiedNames.length) return { side, groups: [], sttmId };
    // Two bounded workers commit each successful batch immediately. A failed
    // batch is retried table-by-table, retaining successful siblings.
    if (qualifiedNames.length > 25) {
      const batches = Array.from({length: Math.ceil(qualifiedNames.length / 25)}, (_, i) => qualifiedNames.slice(i * 25, (i + 1) * 25));
      let next = 0;
      await Promise.all(Array.from({length: 2}, async () => {
        while (next < batches.length && (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder.activeSttmId === sttmId) await dispatch(fetchAttributes({qualifiedNames: batches[next++], side}));
      }));
      return {side, groups: [], sttmId};
    }
    const started = performance.now();
    try {
      const attrs = await dbService.getTableAttributes(qualifiedNames);
      const groups: ColumnGroup[] = attrs.map(
        (item: {
          table: TableRef;
          columns: Array<{
            column_name: string;
            data_type: string;
            is_primary_key?: boolean;
            is_foreign_key?: boolean;
          }>;
        }) => ({
          table: item.table.table,
          qualifiedName: `${item.table.database}.${item.table.schema}.${item.table.table}`,
          columns: item.columns.map(
            (c): Column => ({
              name: c.column_name,
              type: c.data_type,
              isPrimaryKey: !!c.is_primary_key,
              isForeignKey: !!c.is_foreign_key,
              tableName: item.table.table,
            })
          ),
        })
      );
      console.info("Table columns loaded", {tables: qualifiedNames.length, elapsedMs: Math.round(performance.now() - started)});
      return { side, groups, sttmId };
    } catch (err) {
      if (qualifiedNames.length > 1) {
        for (const name of qualifiedNames) {
          if ((getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder.activeSttmId !== sttmId) break;
          await dispatch(fetchAttributes({qualifiedNames: [name], side}));
        }
        return {side, groups: [], sttmId};
      }
      console.warn("Table columns failed", {tables: qualifiedNames.length, elapsedMs: Math.round(performance.now() - started), error: getErrorMessage(err, "Metadata request failed")});
      return rejectWithValue({sttmId, message: getErrorMessage(err, "Unable to load attributes.")});
    }
  }
);

/** Fetch relationships for currently selected source tables. */
export const fetchRelationships = createAsyncThunk(
  "sttmBuilder/fetchRelationships",
  async (options: { forceRefresh?: boolean } | undefined, { getState, rejectWithValue }) => {
    const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
    const selectedSourceTables = resolveSelectedSourceTables(state);
    const derived = state.derivedSources.filter((source) => source.isSelected && source.sqlText)
      .map((source) => ({ id: source.id, sql: source.sqlText! }));

    if (selectedSourceTables.length + derived.length < 2) {
      return [];
    }

    try {
      const relationships = await dbService.getTableRelationships(
        selectedSourceTables.map((table) => makeTableRef(table.qualifiedName)),
        options?.forceRefresh ?? false,
        derived,
      );

      return relationships.map(
        (item: {
          id?: string;
          left_table: TableRef;
          right_table: TableRef;
          left_relation_id?: string | null;
          right_relation_id?: string | null;
          constraint_name?: string | null;
          join_type?: "INNER" | "LEFT" | "RIGHT" | "FULL";
          source?: "FOREIGN_KEY" | "USER_DEFINED" | "SEMANTIC_VIEW" | "LEARNED" | null;
          locked?: boolean;
          review_required?: boolean;
          confidence?: number | null;
          review_reason?: string | null;
          evidence?: Record<string, unknown> | null;
          conditions?: Array<{
            left_column?: string;
            right_column?: string;
            operator?: string;
          }>;
        }): JoinConfig => {
          const leftTableId = item.left_relation_id ?? `${item.left_table.database}.${item.left_table.schema}.${item.left_table.table}`;
          const rightTableId = item.right_relation_id ?? `${item.right_table.database}.${item.right_table.schema}.${item.right_table.table}`;
          const baseId = item.source === "LEARNED" && item.id
            // A learned edge can share its table pair with a semantic edge.
            ? item.id
            : item.id ?? (item.constraint_name?.trim()
              ? item.constraint_name
              : `${leftTableId}__${rightTableId}`);

          return {
            id: baseId,
            leftTableId,
            rightTableId,
            joinType: item.join_type ?? "INNER",
            constraintName: item.constraint_name ?? undefined,
            source: item.source ?? "FOREIGN_KEY",
            locked: item.locked ?? true,
            reviewRequired: item.review_required ?? false,
            confidence: item.confidence ?? null,
            reviewReason: item.review_reason ?? null,
            evidence: item.evidence ?? null,
          conditions: (item.conditions ?? [])
              .filter(
                (condition) =>
                  (condition.left_column || (condition as { fk_column?: string }).fk_column) &&
                  (condition.right_column || (condition as { pk_column?: string }).pk_column)
              )
              .map((condition) => ({
                leftColumn:
                  (condition.left_column ??
                    (condition as { fk_column?: string }).fk_column) as string,
                rightColumn:
                  (condition.right_column ??
                    (condition as { pk_column?: string }).pk_column) as string,
                operator: condition.operator ?? "=",
                ...joinConnectorPayload((condition as { connector?: unknown }).connector),
              })),
          };
        }
      );
    } catch (err) {
      return rejectWithValue(getErrorMessage(err, "Unable to load table relationships."));
    }
  }
);

export const fetchDerivedSources = createAsyncThunk(
  "sttmBuilder/fetchDerivedSources",
  async (_, { rejectWithValue }) => {
    try {
      // The library is shared across mappings; selection remains workspace-local.
      const rows = await dbService.listDerivedSources();
      return {
        derivedSources: rows.map(
        (row): DerivedSource => {
          const sourceTables = row.source_tables ?? [];
          const selectedColumns = row.selected_columns_by_table ?? {};
          const sourceTableIds = sourceTables.map(
            (table) => `${table.database}.${table.schema}.${table.table}`
          );

          return {
            id: row.derived_source_id,
            projectId: row.project_id ?? null,
            sourceName: row.derived_source_name,
            sqlText: row.sql_text,
            definitionSql: row.definition_sql ?? undefined,
            queryScope: row.query_scope ?? {},
            parentDerivedSourceIds: row.parent_derived_source_ids ?? [],
            semanticBundleId: row.semantic_bundle_id ?? null,
            semanticViewName: row.semantic_view_name ?? null,
            semanticLevel: row.semantic_level ?? null,
            upstreamHash: row.upstream_hash ?? null,
            sourceDependencyHash: row.source_dependency_hash ?? null,
            physicalViewName: row.physical_view_name ?? null,
            generatedByRequestId: row.generated_by_request_id ?? null,
            purpose: row.purpose ?? null,
            businessDescription: row.business_description ?? null,
            grain: row.grain ?? null,
            keys: row.keys ?? [],
            outputColumns: row.output_columns ?? [],
            columnSemantics: row.column_semantics ?? [],
            semanticProjection: row.semantic_projection ?? {},
            semanticQuality: row.semantic_quality ?? "incomplete",
            lineageDepth: row.lineage_depth ?? 0,
            drivingTableId: row.driving_table
              ? `${row.driving_table.database}.${row.driving_table.schema}.${row.driving_table.table}`
              : undefined,
            tableIds: sourceTableIds,
            baseSourceTables: row.base_source_tables ?? [],
            selectedColumnsByTable: selectedColumns,
            joins: (row.relationships ?? []).map((relationship, index) => ({
              id:
                relationship.id ??
                relationship.constraint_name ??
                `${relationship.left_table.database}.${relationship.left_table.schema}.${relationship.left_table.table}__${relationship.right_table.database}.${relationship.right_table.schema}.${relationship.right_table.table}__${index}`,
              joinType: relationship.join_type ?? "INNER",
              leftTableId: `${relationship.left_table.database}.${relationship.left_table.schema}.${relationship.left_table.table}`,
              rightTableId: `${relationship.right_table.database}.${relationship.right_table.schema}.${relationship.right_table.table}`,
              conditions: (relationship.conditions ?? []).map((condition, conditionIndex) => ({
                id: `cond-${index + 1}-${conditionIndex + 1}`,
                leftColumn: condition.left_column,
                operator: condition.operator ?? "=",
                rightColumn: condition.right_column,
                ...joinConnectorPayload((condition as { connector?: unknown }).connector),
              })),
            })),
            filters: (row.filters as RuleGroup[] | undefined) ?? [],
            columns: Object.entries(selectedColumns).flatMap(([tableId, columns]) =>
              columns.map((columnName) => ({
                name: columnName,
                tableId,
                tableName: tableId.split(".").pop(),
              }))
            ).length
              ? Object.entries(selectedColumns).flatMap(([tableId, columns]) =>
                  columns.map((columnName) => ({
                    name: columnName,
                    tableId,
                    tableName: tableId.split(".").pop(),
                  }))
                )
              : (row.preview_columns ?? []).map((column) => ({
                  name: column.name,
                  tableId: row.derived_source_id,
                  tableName: row.derived_source_name,
                })),
            previewColumns: (row.preview_columns ?? []).map((column) => ({
              name: column.name,
              dataType: column.data_type,
              isPrimaryKey: column.is_primary_key,
            })),
          };
        }
      ),
        fetchedAt: new Date().toISOString(),
      };
    } catch (err) {
      return rejectWithValue(getErrorMessage(err, "Unable to load derived sources."));
    }
  },
  {
    condition: (_, { getState }) => {
      const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
      // Skip if data is fresh (less than 5 minutes old) and we have derived sources
      if (state.cacheMetadata.derivedSourcesScope === "all" && state.derivedSources.length > 0
          && isCacheFresh(state.cacheMetadata.derivedSourcesFetchedAt)) {
        return false;
      }
      return true;
    },
  }
);

export type AiReviewValueProof = { projectId: string | null; sttmId: string | null;
  sharedRevision: string; valuesRevision: string; reviews: Record<string, string> };

export function autoMapReviewValueProofIsCurrent(state: SttmBuilderState, review: PendingAiMappingReview,
  proof?: AiReviewValueProof): boolean {
  return Boolean(proof && proof.projectId === state.activeProjectId && proof.sttmId === state.activeSttmId
    && proof.sharedRevision === autoMapRevisionHash(autoMapSharedInputs(state))
    && proof.reviews[review.mappingId] === autoMapRevisionHash(stablePreparedContextValue(review))
    && (!review.autoMapSharedRevision || (review.autoMapValuesRevision && review.autoMapValuesRevision === proof.valuesRevision)));
}

export const acceptPendingAiMappingReviews = createAsyncThunk(
  "sttmBuilder/acceptPendingAiMappingReviews",
  async (options: { all?: boolean } | undefined, {dispatch, getState, rejectWithValue}) => {
    try {
      const state = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
      const reviews = options?.all ? state.pendingAiMappingReviews : state.pendingAiMappingReviews.slice(0, 1);
      if (!reviews.length) return;
      const proof: AiReviewValueProof = {projectId: state.activeProjectId, sttmId: state.activeSttmId,
        sharedRevision: autoMapRevisionHash(autoMapSharedInputs(state)), valuesRevision: "",
        reviews: Object.fromEntries(reviews.map(review => [review.mappingId, autoMapRevisionHash(stablePreparedContextValue(review))]))};
      const needsValues = reviews.some(review => review.autoMapValuesRevision || review.mappingMode === "attribute"
        || review.valueBindingIds?.length || /[$@][A-Za-z_]/.test(review.preprocessingRule ?? ""));
      const values = state.activeProjectId && needsValues
        ? await listProjectAttributes(state.activeProjectId) : [];
      proof.valuesRevision = autoMapRevisionHash(autoMapValuesSignature(values));
      const current = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
      if (!options?.all && current.pendingAiMappingReviews[0] !== reviews[0]) {
        throw new Error("The pending suggestion changed. Review the current suggestion before applying.");
      }
      if (current.activeProjectId !== proof.projectId || current.activeSttmId !== proof.sttmId
          || autoMapRevisionHash(autoMapSharedInputs(current)) !== proof.sharedRevision)
        throw new Error("Mapping inputs changed while checking the proposal. Rerun Auto-map before accepting it.");
      if (options?.all) dispatch(applyAllPendingAiMappingReviews(proof));
      else {
        dispatch(applyPendingAiMappingReview(proof));
        const after = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
        if (after.pendingAiMappingReviews[0] === current.pendingAiMappingReviews[0])
          throw new Error(after.errorState.autoMap ?? "The suggestion could not be applied. Review the current mapping and retry.");
      }
    } catch (error) {
      return rejectWithValue(getErrorMessage(error, "Could not verify current project Values. Proposals were retained."));
    }
  },
);

/** Run auto-mapping. */
export const runAutoMap = createAsyncThunk(
  "sttmBuilder/runAutoMap",
  async (options: AutoMapOptions | undefined, { dispatch, getState, rejectWithValue, requestId }) => {
    const currentState = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
    // pending runs before the thunk. Send the original rows, not UI PROCESSING.
    const state = currentState.autoMapRun ? {
      ...currentState,
      mappings: currentState.mappings.map((mapping) => currentState.autoMapRun?.baseline[mapping.id] ?? mapping),
    } : currentState;
    const selectedSourceTables = resolveSelectedSourceTables(state);
    const selectedTargetTable = resolveSelectedTargetTable(state);
    if ((!selectedSourceTables.length && !state.derivedSources.some((source) => source.isSelected)) || !state.targetAttributeGroup) {
      return rejectWithValue("Auto-map requires a selected source or derived source and loaded target columns.");
    }

    try {
      let scope = autoMapScope(state, options);
      const projectAttributes = state.activeProjectId ? await listProjectAttributes(state.activeProjectId) : [];
      const valuesSignature = autoMapValuesSignature(projectAttributes);
      const valuesRevision = autoMapRevisionHash(valuesSignature);
      const retryPlan = options?.action === "retry_unresolved" ? autoMapRetryPlan(state, scope.names, valuesRevision) : null;
      if (retryPlan) {
        if (!retryPlan.names.length)
          throw new Error("These targets still need a business Value or rule. Update that input before retrying: " + retryPlan.blocked.join(", "));
        scope = {...scope, names: retryPlan.names};
        if (retryPlan.blocked.length) dispatch(autoMapStreamStatus({text:
          "Holding unchanged missing-input targets: " + retryPlan.blocked.join(", ")}));
      }
      const capabilities = scope.explicitScope || scope.mode !== "preserve_and_complete"
        ? await workbenchService.getAutoMapCapabilities(state.activeProjectId ?? "")
        : null;
      // Every engine scopes work through data.attributes. Resolution metadata
      // is an optional contract for installations that enabled the fast path.
      const useResolutionMetadata = !capabilities || (
        capabilities.selected_scope && (scope.mode === "preserve_and_complete" || capabilities.reevaluation)
      );
      const sourceColumnNames = state.sourceAttributeGroups.flatMap((group) =>
        group.columns.map((column) => String(column.name || '')).filter(Boolean),
      );
      const derivedColumnNames = state.derivedSources
        .filter((source) => source.isSelected)
        .flatMap((source) =>
          (source.previewColumns ?? source.columns ?? [])
            .map((column) => String(column.name || ''))
            .filter(Boolean),
        );
      const candidateSourceNames = [...sourceColumnNames, ...derivedColumnNames];
      const targetAttributes = state.targetAttributeGroup.columns
        .filter((col) => !!col.name && scope.names.includes(String(col.name)))
        .map((col, index) => ({
          target_table: makeTableRef(state.targetAttributeGroup!.qualifiedName),
          target_attribute: col.name as string,
          target_data_type: col.type ?? null,
          target_description: null,
          source_mappings: null,
          _original_index: index,
        }))
        .sort((left, right) => {
          const leftScore = estimateAutoMapComplexity(left.target_attribute, candidateSourceNames);
          const rightScore = estimateAutoMapComplexity(right.target_attribute, candidateSourceNames);
          if (leftScore !== rightScore) {
            return leftScore - rightScore;
          }
          return left._original_index - right._original_index;
        })
        .map(({ _original_index, ...attribute }) => {
          void _original_index;
          return attribute;
        });
      if (!targetAttributes.length) {
        throw new Error("No target attributes are available for auto-map.");
      }
      const mappingIdsByTarget = new Map(
        state.mappings.map((mapping) => [normalizeTargetKey(mapping.targetColumn), mapping.id]),
      );
      dispatch(
        autoMapBatchesInitialized({
          requestId,
          totalCount: targetAttributes.length,
        }),
      );
      let semanticBundleId = state.semanticBundleId;
      let semanticViewName = state.semanticViewName;
      let semanticContextItems = state.semanticContextItems;
      let semanticLineage = state.semanticLineage;
      let semanticDatahubContext = state.semanticDatahubContext;
      let processedCount = 0;
      const targetOutcomeCodes: Record<string, string> = {};
      const failures: string[] = [];
      const autoMappingReviewHolder: { current: AutoMapPreservationReview | null } = {
        current: null,
      };
      const selectedDerivedSourceIds = getSelectedDerivedSourceIds(state.derivedSources);
      const semanticSignature = autoMapSourceInputs(state);
      const reusablePreparedContext = Boolean(state.workspaceContextId && state.workspaceContextHash
        && (state.workspaceContextStatus === "ready" || state.workspaceContextStatus === "partial")
        && state.semanticDependencySignature === semanticSignature);
      let preparedHandle = {workspace_context_id: state.workspaceContextId, workspace_context_hash: state.workspaceContextHash};
      if (!reusablePreparedContext) {
        dispatch(autoMapStreamStatus({text: "Loading published semantics and prepared evidence..."}));
        const preparation = preparedWorkspaceSnapshot(snapshotFromState(state, "auto_map.requested", {
          page: "mapping", surface: "MAPPING",
        }) as unknown as Record<string, unknown>);
        const prepared = await preparedContextService.prepare({workspace: preparation.workspace});
        preparedHandle = prepared;
        dispatch(applyPreparedWorkspaceContext({context: prepared, snapshotHash: preparation.dependencyHash}));
        semanticBundleId = prepared.semantic_bundle_id ?? semanticBundleId;
      }
      dispatch(autoMapSemanticPrepared({signature: semanticSignature, semanticBundleId, semanticViewName,
        semanticContextItems, semanticLineage, semanticDatahubContext}));
      const requestSharedInputs = autoMapSharedInputs((getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder);
      dispatch(
        autoMapStreamStatus({
          text: "Prepared evidence ready. Starting Auto-map...",
        }),
      );

      const workspaceSnapshot = snapshotFromState({...state, semanticBundleId, semanticViewName,
        semanticContextItems, semanticLineage, semanticDatahubContext}, "auto_map.requested", {
        page: "mapping",
        surface: "MAPPING",
        semanticBundleId,
        semanticViewName,
      });

      const enrichedTargetAttributes = targetAttributes.map((attribute) => ({
        ...attribute,
        target_description:
          findTargetDescription(
            semanticContextItems,
            selectedTargetTable?.qualifiedName ?? null,
            attribute.target_attribute,
          ) ?? attribute.target_description,
      }));
      const allMappingIds = enrichedTargetAttributes
        .map((attribute) => mappingIdsByTarget.get(normalizeTargetKey(attribute.target_attribute)))
        .filter((value): value is string => Boolean(value));
      const autoMapRequest = {
        interface: "AUTO_MAP" as const,
        workspace_context_id: preparedHandle.workspace_context_id,
        workspace_context_hash: preparedHandle.workspace_context_hash,
        learning_context_id: state.learningContextId,
        learning_context_hash: state.learningContextHash,
        meta: {
          auto_map_sheet_review_v1: true,
          ...(useResolutionMetadata ? {
            auto_map_resolution_mode: scope.mode,
            ...(scope.explicitScope ? { auto_map_target_scope: scope.names } : {}),
            ...(scope.mode === "reeval_selected" ? { auto_map_reevaluate_targets: scope.existing } : {}),
          } : {}),
          ...(selectedTargetTable ? {auto_map_target_bindings: Object.fromEntries(enrichedTargetAttributes.map(attribute =>
            [attribute.target_attribute, autoMapTargetBindingId(selectedTargetTable.qualifiedName,attribute.target_attribute)]))} : {}),
          ...(retryPlan ? {auto_map_retry_outcomes: retryPlan.hints} : {}),
          auto_map_shared_input_revision: autoMapRevisionHash(requestSharedInputs + valuesSignature),
        },
        thread_id: null,
        source_tables: selectedSourceTables.map((table) => makeTableRef(table.qualifiedName)),
        target_table: selectedTargetTable ? makeTableRef(selectedTargetTable.qualifiedName) : null,
        driving_table: qualifiedTableRefOrNull(state.drivingTableId),
        relationships: buildRelationshipPayload(state.relationships),
        relation_graph: buildRelationGraph(
          selectedSourceTables,
          state.derivedSources,
          state.relationships,
          state.mappings,
          projectAttributes,
          state.sourceQueryModifiers,
        ),
        semantic_context: semanticContextItems,
        selected_columns_by_table: buildSelectedColumnsByTable(state.sourceAttributeGroups),
        selected_derived_sources: selectedDerivedSourceIds,
        semantic_bundle_id: semanticBundleId,
        semantic_view_name: semanticViewName,
        derived_source_lineage: semanticLineage,
        datahub_context: semanticDatahubContext,
        surface: "MAPPING" as const,
        semantic_level_requested: "FULL_REGISTRY" as const,
        attributes: enrichedTargetAttributes,
        project_id: state.activeProjectId,
        sttm_id: state.activeSttmId,
        mapping_intent: state.mappingIntent,
        workspace_context: workspaceSnapshot,
      };
      dispatch(
        autoMapBatchStarted({
          requestId,
          processingIds: allMappingIds,
          targetNames: scope.names,
          targetBindings: autoMapRequest.meta.auto_map_target_bindings,
          processedCount: 0,
          totalCount: enrichedTargetAttributes.length,
        }),
      );

      const assertCurrentInputs = async () => {
        const current = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
        if (!isCurrentAutoMapRun(current, requestId) || !autoMapInputsMatch(current))
          throw new Error("Auto-map results were held because shared inputs changed. The durable job is retained; retry with the current revision.");
        const currentValues = state.activeProjectId ? await listProjectAttributes(state.activeProjectId) : [];
        if (autoMapValuesSignature(currentValues) !== valuesSignature)
          throw new Error("Auto-map results were held because project Values changed. Retry using the current Values.");
        const after = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
        if (!isCurrentAutoMapRun(after, requestId) || !autoMapInputsMatch(after))
          throw new Error("Shared mapping inputs changed while checking Auto-map results.");
      };
      const applyResponse = async (
        response: STTMBuilderEnvelopeResponse,
        targetNames: string[],
        completedCount: number,
      ) => {
        await assertCurrentInputs();
        Object.assign(targetOutcomeCodes, autoMapTargetOutcomeCodes(response));
        const current = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
        if (current.activeSttmId !== state.activeSttmId || current.activeProjectId !== state.activeProjectId
          || (requestId && !isCurrentAutoMapRun(current, requestId))) {
          throw new Error("Auto-map finished for a different workspace; its durable result was retained without changing this mapping.");
        }
        autoMappingReviewHolder.current =
          extractAutoMappingReview(response) ?? autoMappingReviewHolder.current;
        semanticBundleId = response.data?.semantic_refresh_status?.bundle_id ?? semanticBundleId;
        semanticViewName = extractSemanticViewNameFromStatus(
          response.data?.semantic_refresh_status as Record<string, unknown> | undefined,
          semanticViewName,
        );
        semanticContextItems =
          normalizeSemanticContextItems(
            response.context?.semantic_context as Array<Record<string, unknown>> | undefined,
          ) ?? semanticContextItems;
        semanticLineage = Array.isArray(response.context?.derived_source_lineage)
          ? response.context.derived_source_lineage
          : semanticLineage;
        semanticDatahubContext =
          (response.context?.datahub_context as Record<string, unknown> | null | undefined) ??
          semanticDatahubContext;
        processedCount = Math.max(processedCount, completedCount);
        dispatch(
          autoMapBatchApplied({
            requestId,
            response,
            valuesRevision: autoMapRevisionHash(valuesSignature),
            validationValuesSignature: firmValuesSignature(projectAttributes),
            completedMappingIds: targetNames
              .map((target) => mappingIdsByTarget.get(normalizeTargetKey(target)))
              .filter((value): value is string => Boolean(value)),
            processedCount,
            totalCount: enrichedTargetAttributes.length,
          }),
        );
      };

      let usedJobApi = false;
      let autoMapOutcome: Record<string, unknown> | null = null;
      try {
        await assertCurrentInputs();
        const startedJob = await workbenchService.startAutoMapJob(autoMapRequest);
        usedJobApi = true;
        const appliedBatches = new Set<string>();
        let job = startedJob;
        let consecutivePollFailures = 0;
        const deadline = Date.now() + 20 * 60 * 1000;
        while (job.status === "queued" || job.status === "running") {
          dispatch(autoMapStreamStatus({requestId,stage:job.stage??job.status,
            text:'',batchCount:job.batch_count}));
          for (const partial of job.partial_responses ?? []) {
            const receiptKey = JSON.stringify([partial.batch_index, partial.response.meta?.auto_map_native_checkpoint_token ?? null,
              partial.response.meta?.auto_map_native_provisional ?? false]);
            if (appliedBatches.has(receiptKey)) continue;
            appliedBatches.add(receiptKey);
            await applyResponse(partial.response, partial.target_attributes, job.completed_attribute_count);
          }
          if (Date.now() >= deadline) {
            throw new Error("Auto-map job exceeded the 20-minute safety timeout.");
          }
          // One durable job is polled until completion. Polling does not launch
          // agent batches; it only reads the latest durable state. A moderate
          // cadence avoids flooding DevTools/Snowflake while preserving timely
          // partial-result delivery.
          const pollDelayMs = job.completed_batch_count > 0 ? 1500 : 2500;
          await new Promise((resolve) => window.setTimeout(resolve, pollDelayMs));
          try {
            job = await workbenchService.getAutoMapJob(job.job_id);
            consecutivePollFailures = 0;
          } catch (pollError) {
            const pollMessage = getErrorMessage(pollError, "Auto-map status request failed.");
            const transient = /network error|timeout|timed out|fetch|connection|502|503|504/i.test(pollMessage);
            consecutivePollFailures += 1;
            if (!transient || consecutivePollFailures > 8) {
              throw pollError;
            }
            const retryDelayMs = Math.min(15_000, 1_500 * (2 ** (consecutivePollFailures - 1)));
            dispatch(
              autoMapStreamStatus({
                text: `Connection interrupted while checking Auto-map. The durable job is still running; retrying status (${consecutivePollFailures}/8).`,
              }),
            );
            await new Promise((resolve) => window.setTimeout(resolve, retryDelayMs));
          }
        }
        for (const partial of job.partial_responses ?? []) {
          const receiptKey = JSON.stringify([partial.batch_index, partial.response.meta?.auto_map_native_checkpoint_token ?? null,
            partial.response.meta?.auto_map_native_provisional ?? false]);
          if (appliedBatches.has(receiptKey)) continue;
          appliedBatches.add(receiptKey);
          await applyResponse(partial.response, partial.target_attributes, job.completed_attribute_count);
        }
        if (job.status === "failed") {
          const failure = job.error;
          const detail = failure?.code === "AUTO_MAP_PREPARATION_INVALID"
            ? "Auto-map could not prepare its execution context. Please retry after the workspace finishes loading."
            : failure?.message || "The Auto-map job failed.";
          // Only server-controlled diagnostic identifiers belong in the visible error.
          const reference = failure?.trace_id?.match(/^[A-Za-z0-9_-]{1,128}$/)?.[0];
          const invariant = failure?.invariant?.match(/^[a-z0-9_]{1,80}$/)?.[0];
          // A generic failure names its stage so support can locate it in the job record.
          const stage = failure?.code === "AUTO_MAPPING_JOB_FAILED"
            ? failure.stage?.match(/^[a-z0-9_]{1,80}$/)?.[0]
            : undefined;
          throw new Error(`${detail}${invariant ? ` (${invariant})` : ""}${stage ? ` Stage: ${stage}.` : ""}${reference ? ` Reference: ${reference}.` : ""}`);
        }
        // The merged terminal response is authoritative. Reapply it even when
        // partial batches were streamed so a missing/empty terminal partial
        // cannot silently drop mappings. Application is idempotent, and rows
        // with an unresolved decision remain UNMAPPED for review.
        if (job.response) {
          autoMapOutcome = {
            job_id: job.job_id,
            request_id: job.request_id,
            project_id: state.activeProjectId,
            sttm_id: state.activeSttmId,
            prepared_context_hash: job.prepared_context_hash,
            workspace_dependency_hash: preparedWorkspaceSnapshot(workspaceSnapshot as unknown as Record<string, unknown>).dependencyHash,
            status: job.status,
            mappings: job.response.result && "mappings" in job.response.result ? job.response.result.mappings : {},
            review: extractAutoMappingReview(job.response),
            preservation: extractAutoMapPreservation(job.response),
            resolution: autoMapRecord(autoMapRecord(job.response.meta)?.automap_resolution),
          };
          await applyResponse(
            job.response,
            enrichedTargetAttributes.map((attribute) => attribute.target_attribute),
            enrichedTargetAttributes.length,
          );
        }
        processedCount = enrichedTargetAttributes.length;
      } catch (jobError) {
        const jobMessage = getErrorMessage(jobError, "");
        const canUseCompatibilityStream =
          !usedJobApi &&
          /not an auto-map operation|worker service is not configured|404|not found/i.test(jobMessage);
        if (!canUseCompatibilityStream) throw jobError;
        dispatch(
          autoMapStreamStatus({
            text: "Durable Auto-map jobs are unavailable locally; using one compatibility request.",
          }),
        );
        let response: STTMBuilderEnvelopeResponse | null = null;
        for await (const event of workbenchService.invokeStream(autoMapRequest)) {
          if (
            (
              event.event === "status" ||
              event.event === "context.resolved" ||
              event.event === "activity.started" ||
              event.event === "activity.progress" ||
              event.event === "activity.completed"
            ) &&
            typeof event.data.message === "string"
          ) {
            dispatch(autoMapStreamStatus({requestId,text:"",stage:"model_run"}));
          } else if (event.event === "error" || event.event === "response.failed") {
            throw new Error(event.data.message || "Auto-map streaming request failed.");
          } else if (event.event === "final" || event.event === "response.completed") {
            response = event.data;
          }
        }
        if (!response) throw new Error("Auto-map returned no final response.");
        autoMapOutcome = {
          request_id: response.request_id,
          project_id: state.activeProjectId,
          sttm_id: state.activeSttmId,
          status: response.data?.status,
          mappings: response.result && "mappings" in response.result ? response.result.mappings : {},
          review: extractAutoMappingReview(response),
          preservation: extractAutoMapPreservation(response),
          resolution: autoMapRecord(autoMapRecord(response.meta)?.automap_resolution),
        };
        await applyResponse(
          response,
          enrichedTargetAttributes.map((attribute) => attribute.target_attribute),
          enrichedTargetAttributes.length,
        );
      }
      if (autoMapOutcome) {
        const latest = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
        const previous = autoMapRecord(autoMapRecord(state.autoMapOutcome)?.retry_context_by_target) ?? {};
        autoMapOutcome.retry_context_by_target = {...previous, ...Object.fromEntries(latest.mappings
          .filter(mapping => scope.names.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn))).map(mapping => [mapping.targetColumn, {
            outcome_code: targetOutcomeCodes[mapping.targetColumn] ?? "no_supported_mapping",
            shared_revision: autoMapRevisionHash(autoMapSharedInputs(latest)), values_revision: valuesRevision,
            row_revision: autoMapRevisionHash(autoMapInputSignature(mapping)),
          }]))};
      }
      const latestState = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
      const outcomeMappings = autoMapRecord(autoMapRecord(autoMapOutcome)?.mappings);
      const unresolvedCount = outcomeMappings ? scope.names.filter(name => {
        const entry = Object.entries(outcomeMappings).find(([target]) =>
          targetKeyVariants(target).has(normalizeTargetKey(name)));
        return !entry || autoMapRecord(entry[1])?.transformation_classification === "unresolved";
      }).length : autoMappingReviewHolder.current?.unresolved_count ?? failures.length;
      const completion = autoMapCompletionCounts(latestState, scope.names, requestId, unresolvedCount);
      if (autoMapOutcome) {
        autoMapOutcome.completion = completion;
        autoMapOutcome.browser_generation_id = requestId;
      }
      return {
        completion,
        processedCount,
        autoMapOutcome,
        sheetReviewV1: true,
        totalCount: targetAttributes.length,
        failedTargets:
          autoMappingReviewHolder.current?.recommendations
            .filter((item) => item.severity === "action_required")
            .map((item) => item.target_attribute) ?? failures,
        autoMappingReview: autoMappingReviewHolder.current,
        reviewSummary: autoMappingReviewHolder.current
          ? formatAutoMappingReview(autoMappingReviewHolder.current)
          : null,
        semanticBundleId,
        semanticViewName,
        semanticContextItems,
        semanticLineage,
        semanticDatahubContext,
      };
    } catch (err) {
      return rejectWithValue(getErrorMessage(err, "Auto-map failed."));
    }
  },
  { condition: (_options, { getState }) => !(getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder.mappingLoading },
);

/** Choosing a draft is separate from explicitly validating or confirming it. */
export const selectSheetCandidate = createAsyncThunk(
  "sttmBuilder/selectSheetCandidate",
  async (options: { mappingId: string; candidateId: string; confirm?: boolean; validateOnly?: boolean }, {getState, dispatch}) => {
    const state = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
    if (state.mappingLoading) throw new Error("Wait for Auto-map to finish before reviewing candidates.");
    const row = state.mappings.find(item => item.id === options.mappingId);
    const candidate = row?.aiCandidates?.find(item => item.candidate_id === options.candidateId)
      ?? (row && options.candidateId === "__current_definition__" && options.validateOnly ? currentValidationCandidate(row) : null);
    if (!row || !candidate || !concreteCandidate(candidate)) throw new Error("No concrete candidate is available for this row.");
    if (!candidatePolicyCompatible(candidate)) throw new Error("This historical AI candidate is display-only. Generate a fresh candidate before applying or validating it.");
    const signature = autoMapInputSignature(row);
    const shared = autoMapSharedInputs(state);
    if (!options.confirm && !options.validateOnly) {
      dispatch(sheetCandidateValidated({...options, signature, shared, draftOnly: true}));
      return;
    }
    const catalog = reviewCatalog(resolveSelectedSourceTables(state),state.derivedSources);
    const validatesCurrent = options.validateOnly && (options.candidateId === "__current_definition__" || definitionKey(row,catalog) === definitionKey(candidate,catalog));
    const proposed = validatesCurrent ? {...row} : {...row, ...candidateRowUpdates(candidate)};
    const invalidate = (reason: string, category: CandidateValidationFailure['category']) => {
      const now = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
      if (now.activeProjectId === state.activeProjectId && now.activeSttmId === state.activeSttmId) {
        dispatch(sheetCandidateInvalidated({...options, signature, shared, reason, category}));
      }
    };
    let result;
    let values: Awaited<ReturnType<typeof listProjectAttributes>>;
    try {
      values = state.activeProjectId ? await listProjectAttributes(state.activeProjectId) : [];
      result = await dbService.compileMappingSql({
        project_id: state.activeProjectId,
        relation_graph: buildRelationGraph(resolveSelectedSourceTables(state), state.derivedSources,
          state.relationships, [proposed], values, state.sourceQueryModifiers),
        driving_relation_id: state.drivingTableId,
        mappings: [{target_column: row.targetColumn, target_type: row.targetType,
          source_columns: proposed.sourceColumns, source_dependencies: proposed.sourceDependencies,
          mapping_mode: proposed.mappingMode, constant_value: proposed.constantValue,
          attribute_name: proposed.attributeName, value_binding_ids: proposed.valueBindingIds,
          expression: proposed.expression, rule: proposed.rule, status: "MAPPED"}],
        validate_with_explain: true, allow_unresolved_placeholders: false,
      });
    } catch (cause) {
      const status = (cause as {response?: {status?: number}})?.response?.status;
      const knownFailure = status === 400 || status === 422;
      invalidate(knownFailure ? "The candidate failed source, Value or SQL validation." : "Required validation is unavailable. Try again when the validation service is available.", knownFailure ? 'sql' : 'validation');
      throw cause;
    }
    if (!result.valid || !result.ready || result.unresolved_placeholders.length) {
      const reason = result.warnings.join(" ") || "The candidate failed validation against the current mapping.";
      const category = result.unresolved_placeholders.length ? 'value'
        : (result.valid && !result.ready) || /(?:validation|explain|checks?|graph|service).*(?:unavailable|not available)|could not.*validat|unable to.*validat|not.*validated/i.test(reason) ? 'validation'
        : /value|placeholder|\$[A-Za-z_]/i.test(reason) ? 'value'
        : /source|column|relation|join/i.test(reason) ? 'source' : 'sql';
      invalidate(reason, category);
      throw new Error(reason);
    }
    const current = (getState() as {sttmBuilder: SttmBuilderState}).sttmBuilder;
    const currentRow = current.mappings.find(item => item.id === row.id);
    if (!currentRow || current.activeProjectId !== state.activeProjectId || current.activeSttmId !== state.activeSttmId
      || current.mappingLoading || autoMapInputSignature(currentRow) !== signature || autoMapSharedInputs(current) !== shared
      || JSON.stringify(currentRow.aiCandidates) !== JSON.stringify(row.aiCandidates)) {
      throw new Error("Mapping inputs changed during validation. Review the current row and try again.");
    }
    if (options.validateOnly) dispatch(sheetCandidateRevalidated({...options, signature, shared, valuesSignature:firmValuesSignature(values)}));
    else dispatch(sheetCandidateValidated({...options, signature, shared, valuesSignature:firmValuesSignature(values)}));
  },
);

/** Send chat message to agent. */
export const sendChatMessage = createAsyncThunk(
  "sttmBuilder/sendChatMessage",
  async (message: string, { dispatch, getState, rejectWithValue }) => {
    const trimmed = message.trim();
    if (!trimmed) {
      return rejectWithValue({
        userMessage: "",
        errorMessage: "Please enter a message before sending.",
        semanticRefresh: null,
        messageId: createChatMessageId(),
      });
    }
    const messageId = createChatMessageId();
    dispatch(assistantStreamStarted({ messageId }));
    const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
    const selectedTargetTable = resolveSelectedTargetTable(state);
    const selectedSourceTables = resolveSelectedSourceTables(state).map((table) =>
      makeTableRef(table.qualifiedName),
    );
    const selectedMappingIds = state.selectedMappingIds;
    const selectedDerivedSourceIds = getSelectedDerivedSourceIds(state.derivedSources);
    const relationships = buildRelationshipPayload(state.relationships);
    const loweredMessage = trimmed.toLowerCase();
    const isDerivedSourcePrompt = isDerivedSourceGenerationText(loweredMessage);
    const currentAssistantPage = getCurrentAssistantPage();
    const surface = getCurrentAssistantSurface(currentAssistantPage, isDerivedSourcePrompt);
    const chatTargetMappings = resolveChatTargetMappings(state, trimmed);
    const requestedConstantValue =
      chatTargetMappings.length === 1 ? parseRequestedConstantValue(trimmed) : null;
    // Always use FULL_REGISTRY for the best agent experience - it provides full semantic views with reading instructions
    const requestedSemanticLevel: SemanticLevel = "FULL_REGISTRY";
    const shouldUseStructuredTransformationIntent =
      currentAssistantPage === "mapping" &&
      chatTargetMappings.length > 0 &&
      (isTransformationPrompt(loweredMessage) || isMappingMutationPrompt(loweredMessage));
    // The STTM Builder is the single product-facing orchestrator. Do not make
    // routing decisions from frontend keywords: the orchestrator decides
    // whether to answer from prepared context or invoke Analyst/search/a
    // specialist. This also avoids the extra general-conversation hop.
    const useDirectWorkbenchStream = true;
    const selectedTableIds = [
      ...resolveSelectedSourceTables(state).map((table) => table.qualifiedName),
      ...selectedDerivedSourceIds,
    ];
    const semanticRefresh: SemanticRefreshResult | null = null;
    const semanticBundleId = state.semanticBundleId;
    const semanticViewName = state.semanticViewName;
    const semanticContextItems = state.semanticContextItems;
    const semanticLineage = state.semanticLineage;
    const semanticDatahubContext = state.semanticDatahubContext;
    const semanticLevelForRequest: SemanticLevel = requestedSemanticLevel;
    const semanticBundleHash = state.semanticBundleHash;
    const learningContextId = state.learningContextId;
    const learningContextHash = state.learningContextHash;
    const workspaceContextId = state.workspaceContextId;
    const workspaceContextHash = state.workspaceContextHash;
    const threadId = state.agentThreadId;
    const parentMessageId = state.agentParentMessageId;
    const streamBatchingEnabled = process.env.NEXT_PUBLIC_AGENT_STREAM_BATCHING_V1 !== "false";
    let answerRenderBuffer = "";
    let sqlRenderBuffer = "";
    let renderFlushTimer: number | null = null;
    const flushRenderBuffers = () => {
      if (renderFlushTimer !== null) {
        window.clearTimeout(renderFlushTimer);
        renderFlushTimer = null;
      }
      if (answerRenderBuffer) {
        const text = answerRenderBuffer;
        answerRenderBuffer = "";
        dispatch(assistantStreamDelta({ messageId, text }));
      }
      if (sqlRenderBuffer) {
        const text = sqlRenderBuffer;
        sqlRenderBuffer = "";
        dispatch(assistantStreamSqlDelta({ messageId, text }));
      }
    };
    const queueRenderDelta = (kind: "answer" | "sql", text: string) => {
      if (kind === "answer") answerRenderBuffer += text;
      else sqlRenderBuffer += text;
      if (renderFlushTimer === null) {
        // Never await a rendering timer in the network reader. Background-tab
        // timer throttling otherwise makes already-received tokens take minutes.
        renderFlushTimer = window.setTimeout(flushRenderBuffers, streamBatchingEnabled ? 50 : 0);
      }
    };
    try {
      const pushStatus = (
        text: string,
        phase?: string | null,
        elapsedSeconds?: number | null,
      ) =>
        dispatch(assistantStreamStatus({ messageId, text, phase, elapsedSeconds }));

      if (requestedConstantValue && chatTargetMappings.length === 1) {
        return {
          userMessage: trimmed,
          response: buildConstantMappingProposal(
            state,
            chatTargetMappings[0],
            requestedConstantValue,
          ),
          selectedTableIds,
          drivingTableId: state.drivingTableId,
          selectedMappingIds: [chatTargetMappings[0].id],
          semanticRefresh,
          messageId,
        };
      }

      const rawWorkspaceContextForAgent = snapshotFromState(
        state,
        shouldUseStructuredTransformationIntent
          ? "transformation.requested"
          : "assistant.requested",
        {
          page: currentAssistantPage,
          surface,
          semanticBundleId,
          semanticViewName,
        },
      );
      const {
        workspace: workspaceContextForAgent,
        dependencyHash: workspaceSnapshotHash,
      } = preparedWorkspaceSnapshot(
        rawWorkspaceContextForAgent as unknown as Record<string, unknown>,
      );
      const hasSelectedWorkspace =
        selectedSourceTables.length > 0 ||
        selectedDerivedSourceIds.length > 0 ||
        Boolean(selectedTargetTable);
      const hasPreparedWorkspaceContext = Boolean(
        workspaceContextId && workspaceContextHash,
      );
      const preparedContextMatchesCurrentWorkspace = Boolean(
        hasPreparedWorkspaceContext
        && state.workspaceContextSnapshotHash === workspaceSnapshotHash,
      );
      // Context preparation is deliberately background-only.  When the selection
      // changes, keep using the last valid immutable context as a baseline and send
      // the current workspace as an authoritative overlay.  This avoids blocking
      // every question for a full semantic/FIR rebuild while still giving the
      // orchestrator the newly selected tables, columns, joins, and target.
      const sendLiveWorkspaceOverlay =
        hasSelectedWorkspace && !preparedContextMatchesCurrentWorkspace;
      const sendLiveSemanticOverlay =
        sendLiveWorkspaceOverlay || !hasPreparedWorkspaceContext;
      const currentTurnContext = {
        page: rawWorkspaceContextForAgent.page,
        surface: rawWorkspaceContextForAgent.surface,
        action: rawWorkspaceContextForAgent.action,
        project_id: state.activeProjectId,
        sttm_id: state.activeSttmId,
        checked_mapping_row_ids: state.selectedMappingIds,
        active_mapping_row_id: state.activeMappingId,
        driving_relation_id: state.drivingTableId,
        context_dependency_hash: workspaceSnapshotHash,
        auto_map_outcome: rawWorkspaceContextForAgent.auto_map_outcome,
        conversation_history: rawWorkspaceContextForAgent.conversation_history,
        assistant_memory: rawWorkspaceContextForAgent.assistant_memory,
      };
      const transformationAttributes = shouldUseStructuredTransformationIntent && selectedTargetTable
        ? chatTargetMappings.map((mapping) => ({
            selected_mapping: {
              mapping_id: mapping.id,
              source_attributes: mapping.sourceColumns?.length ? mapping.sourceColumns : (mapping.sourceColumn ? [mapping.sourceColumn] : []),
              source_dependencies: mapping.sourceDependencies ?? [],
              expression: mapping.expression,
              preprocessing_rule: mapping.rule,
              preprocessing_nl_rule: mapping.nlRule,
              mapping_mode: mapping.mappingMode ?? "source",
              constant_value: mapping.constantValue ?? null,
              attribute_name: mapping.attributeName ?? null,
              value_binding_ids: mapping.valueBindingIds ?? [],
              transformation_classification: mapping.transformationClassification ?? null,
            },
            target_table: makeTableRef(selectedTargetTable.qualifiedName),
            target_attribute: mapping.targetColumn,
            target_data_type: mapping.targetType ?? null,
            target_description:
              mapping.description ??
              mapping.nlRule ??
              findTargetDescription(
                semanticContextItems,
                selectedTargetTable.qualifiedName,
                mapping.targetColumn,
              ),
            // Derived relations are represented in relation_graph. Physical
            // source mappings are included here when their four-part FQN is known.
            source_mappings: (
              mapping.sourceColumns ??
              (mapping.sourceColumn
                ? mapping.sourceColumn.split(",").map((item) => item.trim()).filter(Boolean)
                : [])
            )
              .flatMap((source) => {
                const parts = source.split(".");
                if (parts.length !== 4) return [];
                return [{
                  table: { database: parts[0], schema: parts[1], table: parts[2] },
                  attribute: parts[3],
                }];
              }) || null,
          }))
        : null;
      // TRANSFORM rules may need firm values (e.g. $BackupOwnerID); give the agent
      // the project's resolved bindings, as Auto-map already does.
      const transformationProjectAttributes = shouldUseStructuredTransformationIntent && state.activeProjectId
        ? await listProjectAttributes(state.activeProjectId)
        : [];
      const stream = useDirectWorkbenchStream
          ? workbenchService.invokeStream({
            interface: shouldUseStructuredTransformationIntent ? "TRANSFORM" : "CHAT",
            operation: shouldUseStructuredTransformationIntent
              ? "sttm.transform"
              : "sttm.chat",
          thread_id: threadId,
          logical_conversation_id: state.agentLogicalConversationId,
          physical_thread_segment: state.agentPhysicalThreadSegment,
          parent_message_id: threadId ? parentMessageId : null,
            message: trimmed,
            attributes: transformationAttributes,
            source_tables: selectedSourceTables,
            target_table: selectedTargetTable ? makeTableRef(selectedTargetTable.qualifiedName) : null,
            driving_table: qualifiedTableRefOrNull(state.drivingTableId),
            relationships,
            relation_graph: buildRelationGraph(
              resolveSelectedSourceTables(state),
              state.derivedSources,
              state.relationships,
              state.mappings,
              transformationProjectAttributes,
              state.sourceQueryModifiers,
            ),
            selected_columns_by_table: buildSelectedColumnsByTable(state.sourceAttributeGroups),
            selected_derived_sources: selectedDerivedSourceIds,
            semantic_context: sendLiveSemanticOverlay ? semanticContextItems : null,
            surface,
            semantic_level_requested: semanticLevelForRequest,
            session_id: state.session ? String(state.session.user_id) : null,
            semantic_bundle_id: semanticBundleId,
            semantic_bundle_hash: semanticBundleHash,
            learning_context_id: learningContextId,
            learning_context_hash: learningContextHash,
            workspace_context_id: workspaceContextId,
            workspace_context_hash: workspaceContextHash,
            semantic_view_name: semanticViewName,
            derived_source_lineage: sendLiveSemanticOverlay ? semanticLineage : null,
            datahub_context: sendLiveSemanticOverlay ? semanticDatahubContext : null,
            mapping_intent: state.mappingIntent,
            project_id: state.activeProjectId,
            sttm_id: state.activeSttmId,
            workspace_context:
              sendLiveWorkspaceOverlay || !hasPreparedWorkspaceContext
                ? { ...workspaceContextForAgent, ...currentTurnContext }
                : currentTurnContext,
          })
        : conversationService.invokeStream({
            operation: "conversation.ask",
            thread_id: threadId,
            logical_conversation_id: state.agentLogicalConversationId,
            physical_thread_segment: state.agentPhysicalThreadSegment,
            parent_message_id: threadId ? parentMessageId : null,
            session_id: state.session ? String(state.session.user_id) : null,
            message: trimmed,
            source_tables: selectedSourceTables,
            target_table: selectedTargetTable ? makeTableRef(selectedTargetTable.qualifiedName) : null,
            driving_table: qualifiedTableRefOrNull(state.drivingTableId),
            relationships,
            selected_columns_by_table: buildSelectedColumnsByTable(state.sourceAttributeGroups),
            selected_derived_sources: selectedDerivedSourceIds,
            requested_sources: ["relationships", "semantic", "recommendations", "feedback", "conversations"],
            semantic_context: sendLiveSemanticOverlay ? semanticContextItems : null,
            semantic_bundle_label: state.semanticBundleLabel,
            semantic_bundle_id: semanticBundleId,
            semantic_bundle_hash: semanticBundleHash,
            learning_context_id: learningContextId,
            learning_context_hash: learningContextHash,
            workspace_context_id: workspaceContextId,
            workspace_context_hash: workspaceContextHash,
            semantic_view_name: semanticViewName,
            derived_source_lineage: sendLiveSemanticOverlay ? semanticLineage : null,
            datahub_context: sendLiveSemanticOverlay ? semanticDatahubContext : null,
            surface,
            semantic_level_requested: semanticLevelForRequest,
            mapping_intent: state.mappingIntent,
            project_id: state.activeProjectId,
            sttm_id: state.activeSttmId,
            workspace_context:
              sendLiveWorkspaceOverlay || !hasPreparedWorkspaceContext
                ? workspaceContextForAgent
                : null,
            checked_mapping_row_ids: selectedMappingIds.length > 0 ? selectedMappingIds : null,
            mapping_rows: selectedMappingIds.length > 0
              ? state.mappings
                  .filter((m) => selectedMappingIds.includes(m.id))
                  .map((m) => ({
                    id: m.id,
                    target_column: m.targetColumn,
                    source_column: m.sourceColumn,
                    source_columns: m.sourceColumns ?? [],
                    mapping_mode: m.mappingMode ?? "source",
                    constant_value: m.constantValue ?? null,
                    attribute_name: m.attributeName ?? null,
                    expression: m.expression,
                    rule: m.rule,
                    status: m.status,
                    confidence_score: m.confidenceScore,
                  }))
              : null,
          });
      let response = null as AssistantEnvelopeResponse | null;
      // The backend streams only the visible answer (data.message of the agent's
      // JSON envelope), so deltas are rendered as they arrive.
      for await (const event of stream) {
        if (
          event.event === "status" ||
          event.event === "context.resolved" ||
          event.event === "activity.started" ||
          event.event === "activity.progress" ||
          event.event === "activity.completed"
        ) {
          let statusText =
            typeof event.data.message === "string" ? event.data.message : "";
          if (
            isDerivedSourcePrompt &&
            statusText === "Checking semantic context for the current selection."
          ) {
            statusText = "Looking for an existing semantic context for this selection.";
          }
          const phase = typeof event.data.phase === "string" ? event.data.phase : null;
          const elapsedSeconds = typeof event.data.elapsed_seconds === "number" ? event.data.elapsed_seconds : null;
          if (statusText) pushStatus(statusText, phase, elapsedSeconds);
          continue;
        }
        if (
          (event.event === "delta" || event.event === "response.text.delta") &&
          typeof event.data.text === "string"
        ) {
          if (event.data.text) {
            queueRenderDelta("answer", event.data.text);
          }
          continue;
        }
        if (
          event.event === "response.sql.delta" &&
          typeof event.data.text === "string"
        ) {
          queueRenderDelta("sql", event.data.text);
          continue;
        }
        if (
          (event.event === "suggestions" || event.event === "suggestions.delta") &&
          Array.isArray(event.data.items)
        ) {
          dispatch(
            assistantStreamOptions({
              messageId,
              options: event.data.items.map((item) => String(item)).filter(Boolean),
            })
          );
          continue;
        }
        if (event.event === "error" || event.event === "response.failed") {
          flushRenderBuffers();
          const failure = event.data as {message?: string; request_id?: string; error?: {detail?: string; title?: string; code?: string}};
          const nested = failure.error;
          const reference = failure.request_id ? ` (request ${failure.request_id}${nested?.code ? `; ${nested.code}` : ""})` : "";
          throw new Error(
            (event.data.message ||
              nested?.detail ||
              nested?.title ||
              "Streaming assistant request failed.") + reference
          );
        }
        if (event.event === "final" || event.event === "response.completed") {
          flushRenderBuffers();
          response = event.data as AssistantEnvelopeResponse;
        }
      }
      flushRenderBuffers();
      if (!response) {
        throw new Error("The assistant stream ended without a final response.");
      }
      return {
        userMessage: trimmed,
        response,
        selectedTableIds,
        drivingTableId: state.drivingTableId,
        selectedMappingIds: shouldUseStructuredTransformationIntent
          ? chatTargetMappings.map((mapping) => mapping.id)
          : selectedMappingIds,
        semanticRefresh,
        workspaceSnapshotHash,
        messageId,
      };
    } catch (err) {
      flushRenderBuffers();
      console.error("Assistant stream failed", err);
      const errorMessage = getErrorMessage(
        err,
        "I could not reach the assistant just now. Please try again."
      );
      dispatch(
        assistantStreamFailed({
          messageId,
          errorMessage,
        })
      );
      return rejectWithValue({
        userMessage: trimmed,
        errorMessage,
        semanticRefresh,
        messageId,
      });
    }
  }
);

export const submitChatFeedback = createAsyncThunk(
  "sttmBuilder/submitChatFeedback",
  async (
    payload: { messageId: string; requestId?: string | null; conversationId?: string | null; rating: number; comment?: string | null },
    { getState, rejectWithValue },
  ) => {
    const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
    try {
      const response = await conversationService.invoke({
        operation: "conversation.feedback",
        message: "",
        thread_id: payload.conversationId ?? state.agentThreadId,
        source_tables: resolveSelectedSourceTables(state)
          .map((table) => makeTableRef(table.qualifiedName)),
        relationships: buildRelationshipPayload(state.relationships),
        selected_columns_by_table: buildSelectedColumnsByTable(state.sourceAttributeGroups),
        selected_derived_sources: getSelectedDerivedSourceIds(state.derivedSources),
        semantic_context: state.semanticContextItems,
        semantic_bundle_id: state.semanticBundleId,
        semantic_bundle_label: state.semanticBundleLabel,
        semantic_view_name: state.semanticViewName,
        derived_source_lineage: state.semanticLineage,
        datahub_context: state.semanticDatahubContext,
        surface: state.targetAttributeGroup ? "MAPPING" : "SOURCE_SELECTION",
        semantic_level_requested: (state.semanticLevel as SemanticLevel | null) ?? "FULL_REGISTRY",
        session_id: state.session ? String(state.session.user_id) : null,
        mapping_intent: state.mappingIntent,
        feedback: {
          category: "agent_quality",
          rating: payload.rating,
          comment: payload.comment ?? null,
          target_request_id: payload.requestId ?? null,
          feedback_type: "assistant_response_rating",
          entity_type: "assistant_response",
          entity_id: payload.requestId ?? payload.messageId,
          context_key: state.workspaceContextHash,
          selection_context: {
            project_id: state.activeProjectId,
            sttm_id: state.activeSttmId,
            target_table: state.targetAttributeGroup?.qualifiedName ?? null,
            source_tables: resolveSelectedSourceTables(state).map((table) => table.qualifiedName),
            semantic_bundle_id: state.semanticBundleId,
          },
        },
      });
      return {
        messageId: payload.messageId,
        requestId: response.request_id ?? payload.requestId ?? null,
        rating: payload.rating,
      };
    } catch (err) {
      return rejectWithValue({
        messageId: payload.messageId,
        errorMessage: getErrorMessage(err, "Could not save feedback right now."),
      });
    }
  },
);

export const fetchAssistantSignals = createAsyncThunk(
  "sttmBuilder/fetchAssistantSignals",
  async (_, { rejectWithValue }) => {
    try {
      return await conversationService.listSignals();
    } catch (err) {
      return rejectWithValue(getErrorMessage(err, "Could not load assistant signals."));
    }
  },
);

export const updateAssistantPreferences = createAsyncThunk(
  "sttmBuilder/updateAssistantPreferences",
  async (settings: AssistantPreferenceState, { rejectWithValue }) => {
    try {
      return await conversationService.updateAssistantSettings(settings);
    } catch (err) {
      return rejectWithValue(getErrorMessage(err, "Could not update assistant settings."));
    }
  },
);

let _firRecommendationCorrelationCounter = 0;

export function abortPendingEvaluateSignals() {
  // Invalidate a result that belongs to an older workspace snapshot without
  // cancelling its HTTP request. Browser-level cancellation made healthy,
  // superseded evaluations appear as failed requests in DevTools.
  _firRecommendationCorrelationCounter += 1;
}

export const evaluateFirRecommendations = createAsyncThunk(
  "sttmBuilder/evaluateFirRecommendations",
  async (
    payload: {
      checkpoint: string;
      page?: string;
      surface?: string;
      scopeType?: "project" | "schema" | "table" | "table_set" | "target" | "mapping" | "column" | "derived_source";
      candidateAction?: string | null;
      browsingContext?: {
        side?: "source" | "target" | null;
        database?: string | null;
        schema?: string | null;
        visible_candidate_tables?: string[];
        search_text?: string | null;
      } | null;
    },
    { getState, rejectWithValue, signal },
  ) => {
    const correlationId = `fir_eval_${++_firRecommendationCorrelationCounter}`;
    const state = (getState() as { sttmBuilder: SttmBuilderState }).sttmBuilder;
    try {
      const snapshot = snapshotFromState(state, payload.checkpoint, {
        page: payload.page,
        surface: payload.surface,
        milestone: payload.checkpoint,
        scopeType: payload.scopeType,
        candidateAction: payload.candidateAction,
        browsingContext: payload.browsingContext,
      });
      const result = await recommendationService.evaluate(snapshot, {
        checkpoint: payload.checkpoint,
        projectId: state.activeProjectId,
        signal,
      });
      return { ...result, _correlationId: correlationId };
    } catch (err) {
      const name =
        typeof err === "object" && err !== null && "name" in err
          ? String((err as { name?: unknown }).name ?? "")
          : "";
      if (name === "CanceledError" || name === "AbortError") {
        return {
          checkpoint: payload.checkpoint,
          context_key: "",
          scope_key: "",
          primary_question: null,
          items: [],
          total: 0,
          _correlationId: correlationId,
          _cancelled: true,
        };
      }
      return rejectWithValue(getErrorMessage(err, "Could not retrieve FIR recommendations."));
    }
  },
);

export const respondToAssistantSignal = createAsyncThunk(
  "sttmBuilder/respondToAssistantSignal",
  async (
    payload: {
      signalId: string;
      status?: "acknowledged" | "responded" | "dismissed";
      optionSelected?: string | null;
      rating?: number | null;
      comment?: string | null;
    },
    { rejectWithValue },
  ) => {
    try {
      await conversationService.respondToSignal({
        signal_id: payload.signalId,
        status: payload.status ?? "responded",
        option_selected: payload.optionSelected ?? null,
        rating: payload.rating ?? null,
        comment: payload.comment ?? null,
        feedback_type: "business_context",
      });
      return {
        signalId: payload.signalId,
        status: payload.status ?? "responded",
      };
    } catch (err) {
      return rejectWithValue(getErrorMessage(err, "Could not save assistant signal response."));
    }
  },
);

// ─── openSttmFromBackend thunk ──────────────────────────────────────
/**
 * Load a saved STTM from Snowflake into the builder.
 *
 * Fetches the full STTMDetail from the backend, reconstructs the builder state
 * (sources, targets, mapping rows, relationships) from the saved workspace snapshot
 * and metadata rows, and signals the target builder page for navigation.
 *
 * Attribute/column groups are intentionally left empty — the mapping page auto-fetches
 * them on mount via its selectedSourceKey/selectedTargetKey effect.
 */
export const openSttmFromBackend = createAsyncThunk(
  'sttmBuilder/openSttmFromBackend',
  async (
    { sttmId, projectId, fromList }: { sttmId: string; projectId?: string; fromList?: boolean },
    { rejectWithValue },
  ) => {
    try {
      // Reopening must resolve the durable latest pointer, not a prior tab's
      // cached snapshot that predates the completed assistant turn.
      // From a list, the failure message is shown below instead of the generic pop-up.
      const detail = await getSttm(sttmId, { forceRefresh: true, quietErrors: fromList });
      return {
        sttmId,
        projectId: projectId || String(detail.project?.project_id ?? detail.sttm.project_id ?? ""),
        detail,
      };
    } catch (err) {
      if (fromList) reportMappingOpenFailure(sttmId, err);
      return rejectWithValue(getErrorMessage(err, 'Failed to load STTM from Snowflake.'));
    }
  },
);

// ─── slice ─────────────────────────────────────────────────────────

function cloneMappingSnapshot(mapping: MappingState): MappingState {
  return {
    ...mapping,
    aiCandidates: mapping.aiCandidates ? JSON.parse(JSON.stringify(mapping.aiCandidates)) : undefined,
    aiUndoSnapshot: mapping.aiUndoSnapshot ? JSON.parse(JSON.stringify(mapping.aiUndoSnapshot)) : null,
    aiGeneration: mapping.aiGeneration ? {...mapping.aiGeneration} : null,
    sourceColumns: mapping.sourceColumns ? [...mapping.sourceColumns] : undefined,
    candidateSourceColumns: mapping.candidateSourceColumns
      ? [...mapping.candidateSourceColumns]
      : undefined,
    usedInferenceIds: mapping.usedInferenceIds ? [...mapping.usedInferenceIds] : undefined,
    usedRecommendationIds: mapping.usedRecommendationIds
      ? [...mapping.usedRecommendationIds]
      : undefined,
    usedLearningIds: mapping.usedLearningIds ? [...mapping.usedLearningIds] : undefined,
    sourceDependencies: mapping.sourceDependencies ? [...mapping.sourceDependencies] : undefined,
    valueBindingIds: mapping.valueBindingIds ? [...mapping.valueBindingIds] : undefined,
    overrideEvidence: mapping.overrideEvidence ? [...mapping.overrideEvidence] : undefined,
  };
}

function captureManualEditSnapshot(state: SttmBuilderState, mapping: MappingState) {
  if (state.autoMapRun) state.autoMapRun.manualEditsDuringRun = [...new Set([...(state.autoMapRun.manualEditsDuringRun ?? []), mapping.id])];
  state.pendingAiMappingReviews = (state.pendingAiMappingReviews ?? []).filter(review => review.mappingId !== mapping.id);
  if (state.pendingManualEditSnapshots[mapping.id]) {
    return;
  }
  state.pendingManualEditSnapshots[mapping.id] = cloneMappingSnapshot(mapping);
  const baseline = state.autoMapRun?.baseline[mapping.id];
  if (baseline && state.pendingManualEditSnapshots[mapping.id].status === "PROCESSING")
    state.pendingManualEditSnapshots[mapping.id].status = baseline.status === "MAPPED" ? "MAPPED" : "UNMAPPED";
  // A previously saved row being edited is not a new accepted decision until Save.
  mapping.manuallySaved = false;
  state.autoMapBlockedByManualEdits = true;
}

export const sttmBuilderSlice = createSlice({
  name: "sttmBuilder",
  initialState,
  reducers: {
    recordSqlAssistantSummary: (state, action: PayloadAction<{id: string; content: string}>) => {
      if (!action.payload.content.trim()) return;
      const existing = state.chatMessages.find(message => message.id === action.payload.id);
      const latestSqlMessage = [...state.chatMessages].reverse().find(message => message.id?.startsWith("sql-result:"));
      if (existing?.content === action.payload.content || action.payload.id.startsWith("sql-result:") && latestSqlMessage?.content === action.payload.content) return;
      if (existing) { existing.content = action.payload.content; existing.status = "completed"; }
      else state.chatMessages.push({id: action.payload.id, role: "assistant", content: action.payload.content, status: "completed"});
      state.assistantUnreadCount += 1;
    },
    clearAssistantSignalsForContext: (state) => {
      state.assistantSignals = [];
      state.assistantInferences = [];
      state.assistantUnreadCount = 0;
      state.firRecommendations = [];
      state.firPrimaryQuestion = null;
      state.firRecommendationCheckpoint = null;
      state.firRecommendationContextKey = null;
      state.firRecommendationLoading = false;
    },
    assistantStreamStarted: (state, action: PayloadAction<{ messageId: string }>) => {
      state.chatMessages.push({
        id: action.payload.messageId,
        role: "assistant",
        content: "",
        isStreaming: true,
        status: "completed",
        traceSteps: [],
        statusPhase: "preparing",
        statusMessage: "Preparing context for your request...",
        elapsedSeconds: null,
      });
    },
    assistantStreamDelta: (
      state,
      action: PayloadAction<{ messageId: string; text: string }>
    ) => {
      const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
      if (!message) return;
      message.content = `${message.content}${action.payload.text}`;
      message.isStreaming = true;
    },
    assistantStreamSqlDelta: (
      state,
      action: PayloadAction<{ messageId: string; text: string }>
    ) => {
      const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
      if (!message) return;
      message.streamingSql = `${message.streamingSql ?? ""}${action.payload.text}`;
      message.isStreaming = true;
    },
    assistantStreamStatus: (
      state,
      action: PayloadAction<{
        messageId: string;
        text: string;
        phase?: string | null;
        elapsedSeconds?: number | null;
      }>
    ) => {
      const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
      if (!message) return;
      const text = action.payload.text.trim();
      // Update status phase and message for progress indicator
      if (action.payload.phase) {
        message.statusPhase = action.payload.phase as ChatMessage["statusPhase"];
        message.statusMessage = text || null;
      }
      if (action.payload.elapsedSeconds !== undefined) {
        message.elapsedSeconds = action.payload.elapsedSeconds;
      }
      if (!text) return;
      const existingSteps = message.traceSteps ?? [];
      if (existingSteps.includes(text)) return;
      message.traceSteps = [...existingSteps, text];
      message.isStreaming = true;
    },
    assistantStreamOptions: (
      state,
      action: PayloadAction<{ messageId: string; options: string[] }>
    ) => {
      const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
      if (!message) return;
      message.options = action.payload.options;
      if (action.payload.options.length) {
        message.status = "needs_input";
      }
    },
    assistantStreamFinished: (
      state,
      action: PayloadAction<{
        messageId: string;
        content: string;
        status?: "completed" | "needs_input" | "failed";
        options?: string[];
      }>
    ) => {
      const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
      if (!message) return;
      const finalContent = action.payload.content.trim();
      if (finalContent) {
        message.content = finalContent;
      }
      message.status = action.payload.status ?? "completed";
      message.options = action.payload.options ?? message.options;
      message.isStreaming = false;
      // Clear status phase when streaming is finished
      message.statusPhase = null;
      message.statusMessage = null;
      message.elapsedSeconds = null;
    },
    assistantStreamFailed: (
      state,
      action: PayloadAction<{ messageId: string; errorMessage: string }>
    ) => {
      const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
      if (message) {
        message.content = message.content.trim()
          ? `${message.content}\n\n> Response interrupted: ${action.payload.errorMessage}`
          : action.payload.errorMessage;
        message.status = "failed";
        message.createdAt = new Date().toISOString();
        message.isStreaming = false;
        message.statusPhase = null;
        message.statusMessage = null;
        message.elapsedSeconds = null;
        return;
      }
      state.chatMessages.push({
        id: action.payload.messageId,
        role: "assistant",
        content: action.payload.errorMessage,
        createdAt: new Date().toISOString(),
        status: "failed",
        isStreaming: false,
      });
    },
    setChatMessageFeedbackStatus: (
      state,
      action: PayloadAction<{ messageId: string; feedbackStatus: "idle" | "sent" | "failed" }>
    ) => {
      const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
      if (!message) return;
      message.feedbackStatus = action.payload.feedbackStatus;
    },
    autoMapStreamStatus: (
      state,
      action: PayloadAction<{ text: string; requestId?:string; stage?:string; batchCount?:number }>
    ) => {
      if(action.payload.requestId && !isCurrentAutoMapRun(state,action.payload.requestId))return;
      const run=state.autoMapRun;
      if(!run || !state.mappingLoading)return;
      const total=run.targetNames?.length??0;
      const done=run.processedTargetNames?.length??0;
      const stage=({queued:'Preparing batches',preparing:'Preparing evidence',source_mapping:'Source agent running',
        transformation:'Transformation agent running',model_run:'Model running',finalizing:'Saving results'} as Record<string,string>)[action.payload.stage??'']
        ?? (action.payload.stage?'Processing mappings':'Preparing mappings');
      state.autoMapStatusMessage = `${stage} · ${done}/${total} targets processed${action.payload.batchCount ? ` · ${action.payload.batchCount} source batches` : ''}`;
    },
    applySemanticRefresh: (
      state,
      action: PayloadAction<SemanticRefreshResult>
    ) => {
      applySemanticRefreshToState(state, action.payload);
    },
    markPreparedWorkspaceContextUpdating: (
      state,
      action: PayloadAction<{ snapshotHash: string }>,
    ) => {
      // Preserve the last good immutable context while the replacement builds.
      // workspaceContextSnapshotHash always describes the installed handle;
      // the pending hash describes the live workspace currently being prepared.
      state.workspaceContextPendingSnapshotHash = action.payload.snapshotHash;
      state.workspaceContextStatus = "updating";
      state.workspaceContextError = null;
    },
    autoMapSemanticPrepared: (state, action: PayloadAction<{
      signature: string; semanticBundleId: string | null; semanticViewName: string | null;
      semanticContextItems: SemanticContextItem[] | null; semanticLineage: unknown[];
      semanticDatahubContext: Record<string, unknown> | null;
    }>) => {
      if (action.payload.signature !== autoMapSourceInputs(state) || !autoMapInputsMatch(state)) return;
      const {signature, ...fields} = action.payload;
      Object.assign(state, fields);
      state.semanticDependencySignature = signature;
      if (state.autoMapRun) state.autoMapRun.sharedInputs = autoMapSharedInputs(state);
    },
    applyPreparedWorkspaceContext: (
      state,
      action: PayloadAction<{
        context: PreparedWorkspaceContext;
        snapshotHash: string;
      }>,
    ) => {
      const prepared = action.payload.context;
      const liveHash = preparedWorkspaceSnapshot(
        snapshotFromState(state, "assistant.requested") as unknown as Record<string, unknown>,
      ).dependencyHash;
      if (action.payload.snapshotHash !== liveHash) return;
      if (state.workspaceContextPendingSnapshotHash && state.workspaceContextPendingSnapshotHash !== action.payload.snapshotHash) return;
      state.workspaceContextId = prepared.workspace_context_id;
      state.workspaceContextHash = prepared.workspace_context_hash;
      state.workspaceContextSnapshotHash = action.payload.snapshotHash;
      state.workspaceContextPendingSnapshotHash = null;
      state.workspaceContextStatus =
        prepared.status === "ready" ? "ready" : prepared.status;
      state.workspaceContextCacheStatus = prepared.cache_source ?? prepared.cache_status;
      state.workspaceContextError =
        prepared.status === "failed"
          ? (prepared.warnings ?? []).join("; ") || "AI context preparation failed."
          : null;
      state.semanticBundleId = prepared.semantic_bundle_id ?? state.semanticBundleId;
      state.semanticBundleHash =
        prepared.semantic_bundle_hash ?? state.semanticBundleHash;
      state.learningContextId =
        prepared.learning_context_id ?? state.learningContextId;
      state.learningContextHash =
        prepared.learning_context_hash ?? state.learningContextHash;
      if (prepared.status === "ready" || prepared.status === "partial") state.semanticDependencySignature = autoMapSourceInputs(state);
    },
    failPreparedWorkspaceContext: (
      state,
      action: PayloadAction<{ snapshotHash: string; error: string }>,
    ) => {
      if (state.workspaceContextPendingSnapshotHash !== action.payload.snapshotHash) return;
      state.workspaceContextPendingSnapshotHash = null;
      // A failed refresh must not invalidate the last usable context.
      state.workspaceContextStatus =
        state.workspaceContextId && state.workspaceContextHash ? "ready" : "failed";
      state.workspaceContextError = action.payload.error;
    },
    toggleSource: (state, action: PayloadAction<{ tableId: string }>) => {
      const { tableId } = action.payload;
      let toggledSelected: boolean | undefined;
      let toggledTable: TableNode | undefined;

      for (const db of state.sourceDatabases) {
        for (const sch of db.schemas) {
          for (const t of sch.tables) {
            if (t.tableId === tableId) {
              t.isSelected = !t.isSelected;
              toggledSelected = t.isSelected;
              toggledTable = { ...t };
            }
          }
        }
      }

      // Imported/saved mappings hydrate the flat list before the user expands
      // the corresponding schema. Those tables must remain fully interactive.
      if (toggledSelected === undefined) {
        const flatTable = state.sources.find((table) => table.tableId === tableId);
        if (flatTable) {
          toggledSelected = !flatTable.isSelected;
        }
      }

      state.sources = state.sources.map((t) =>
        t.tableId === tableId && toggledSelected !== undefined
          ? { ...t, isSelected: toggledSelected }
          : t,
      );
      // The relationship canvas resolves selection from the complete database
      // hierarchy, while the Source Tables list renders the flat collection.
      // A table dragged from a schema that is not the currently active schema
      // must be represented in both collections.
      if (
        toggledSelected &&
        toggledTable &&
        !state.sources.some((table) => table.tableId === tableId)
      ) {
        state.sources.push(toggledTable);
      }

      const selectedSources = resolveSelectedSourceTables(state);
      if (toggledSelected && !state.drivingTableId) {
        state.drivingTableId = tableId;
      } else if (!toggledSelected && state.drivingTableId === tableId) {
        state.drivingTableId = selectedSources.find((t) => t.isSelected)?.tableId ?? null;
      }
      if (!toggledSelected) {
        state.relationships = state.relationships.filter(
          (join) => join.leftTableId !== tableId && join.rightTableId !== tableId,
        );
        state.sourceAttributeGroups = state.sourceAttributeGroups.filter(
          (group) => group.qualifiedName !== tableId,
        );
      }
      state.agentThreadId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
      state.semanticBundleId = null;
      state.semanticBundleLabel = null;
      state.semanticLevel = null;
      state.semanticStatus = null;
      state.semanticViewName = null;
      state.semanticContextSummary = null;
      state.semanticContextItems = null;
      state.semanticLineage = [];
      state.semanticDatahubContext = null;
      state.datahubStatus = null;
      state.autoMapStatusMessage = null;
      state.pendingDerivedSourceDraft = null;
      state.derivedSourceDraftRequested = false;
      state.sourceQuerySql = "";
      state.sourceGroupBySql = "";
      state.sourceOrderBySql = "";
      state.sourceQueryModifiers = {};
      state.pendingAiMappingReviews = [];
    },

    selectTarget: (state, action: PayloadAction<{ tableId: string }>) => {
      const { tableId } = action.payload;
      const previousTarget = state.targets.find((table) => table.isSelected)
        ?? state.targetDatabases.flatMap((database) => database.schemas)
          .flatMap((schema) => schema.tables)
          .find((table) => table.isSelected);
      const nextTarget = state.targets.find((table) => table.tableId === tableId)
        ?? state.targetDatabases.flatMap((database) => database.schemas)
          .flatMap((schema) => schema.tables)
          .find((table) => table.tableId === tableId);
      const previousTargetName = previousTarget?.qualifiedName ?? state.targetAttributeGroup?.qualifiedName ?? "";
      const nextTargetName = nextTarget?.qualifiedName ?? tableId;
      const previousTargetKey = sqlIdentifierKey(previousTargetName);
      const nextTargetKey = sqlIdentifierKey(nextTargetName);
      // Selecting a destination is part of importing a SELECT-only upload, or
      // qualifying the destination named by an upload. Keep its parsed outputs.
      const bindingUpload = state.mappings.some(row => row.id.startsWith("upload:"))
        && (!previousTargetName || (sqlIdentifierParts(previousTargetName).length < 3
          && sqlIdentifierSuffixMatches(nextTargetName, previousTargetName)));
      const retainUploadSql = bindingUpload && selectAuthoredSqlIsCurrent(state);
      const targetChanged = Boolean(previousTargetName && previousTargetKey !== nextTargetKey);
      state.targets = state.targets.map((t) => ({
        ...t,
        isSelected: t.tableId === tableId,
      }));

      if (nextTarget && !state.targets.some(table => table.tableId === tableId)) {
        state.targets.push({ ...nextTarget, isSelected: true });
      }
      if (retainUploadSql) state.authoredSqlSemanticKey = authoredSqlKeyFromState(state);

      for (const db of state.targetDatabases) {
        for (const sch of db.schemas) {
          for (const t of sch.tables) {
            t.isSelected = t.tableId === tableId;
          }
        }
      }
      state.agentThreadId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
      state.semanticBundleId = null;
      state.semanticBundleLabel = null;
      state.semanticLevel = null;
      state.semanticStatus = null;
      state.semanticViewName = null;
      state.semanticContextSummary = null;
      state.semanticContextItems = null;
      state.semanticLineage = [];
      state.semanticDatahubContext = null;
      state.datahubStatus = null;
      state.autoMapStatusMessage = null;
      state.pendingAiMappingReviews = [];
      if (targetChanged) {
        state.autoMapOutcome = null;
        // A mapping row is defined by its target column. Keeping rows from the
        // previous table creates invalid SQL and misleading autosuggestions.
        state.targetAttributeGroup = null;
        if (!bindingUpload) {
          state.mappings = [];
          state.unassignedSqlExpressions = [];
          state.selectedMappingIds = [];
        }
        state.mappingSuggestions = [];
        if (!retainUploadSql) {
          state.mappingSql = "";
          state.authoredSqlSemanticKey = null;
          state.mappingPreviewSql = "";
        }
        state.mappingSqlVariant = null;
        state.compiledMappingSql = "";
        state.compiledMappingPreviewSql = "";
        state.compiledMappingContextHash = null;
        state.compiledMappingScriptSql = "";
        state.compiledMappingReady = false;
      }
    },

    selectAllSources: (state) => {
      let firstSelectedId: string | null = null;

      for (const db of state.sourceDatabases) {
        for (const sch of db.schemas) {
          for (const t of sch.tables) {
            t.isSelected = true;
            if (!firstSelectedId) {
              firstSelectedId = t.tableId;
            }
          }
        }
      }

      state.sources = state.sources.map((t) => ({ ...t, isSelected: true }));

      if (!state.drivingTableId && firstSelectedId) {
        state.drivingTableId = firstSelectedId;
      }
    },

    clearSources: (state) => {
      state.sources = state.sources.map((t) => ({ ...t, isSelected: false }));
      for (const db of state.sourceDatabases) {
        for (const sch of db.schemas) {
          for (const t of sch.tables) {
            t.isSelected = false;
          }
        }
      }
      state.agentThreadId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
      state.drivingTableId = null;
      state.relationships = [];
      state.sourceAttributeGroups = [];
      state.mappingSuggestions = [];
      state.semanticBundleId = null;
      state.semanticBundleLabel = null;
      state.semanticLevel = null;
      state.semanticStatus = null;
      state.semanticViewName = null;
      state.semanticContextSummary = null;
      state.semanticContextItems = null;
      state.semanticLineage = [];
      state.semanticDatahubContext = null;
      state.datahubStatus = null;
      state.autoMapStatusMessage = null;
      state.pendingDerivedSourceDraft = null;
      state.derivedSourceDraftRequested = false;
      state.sourceQuerySql = "";
      state.sourceGroupBySql = "";
      state.sourceOrderBySql = "";
      state.sourceQueryModifiers = {};
      state.pendingAiMappingReviews = [];
    },

    setSourceFilterConditions: (
      state,
      action: PayloadAction<{
        sql: string;
        groups: RuleGroup[];
        baseSql?: string;
        groupBySql?: string;
        orderBySql?: string;
      }>
    ) => {
      state.sourceFilterSql = action.payload.sql;
      state.sourceFilterGroups = cloneRuleGroups(action.payload.groups);
      state.sourceQuerySql = action.payload.baseSql ?? state.sourceQuerySql;
      state.sourceGroupBySql = action.payload.groupBySql ?? "";
      state.sourceOrderBySql = action.payload.orderBySql ?? "";
    },

    clearTargets: (state) => {
      state.targets = state.targets.map((t) => ({ ...t, isSelected: false }));
      for (const db of state.targetDatabases) {
        for (const sch of db.schemas) {
          for (const t of sch.tables) {
            t.isSelected = false;
          }
        }
      }
      state.agentThreadId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
      state.targetAttributeGroup = null;
      state.mappings = [];
        state.unassignedSqlExpressions = [];
      state.selectedMappingIds = [];
      state.mappingSuggestions = [];
      state.mappingSql = "";
      state.authoredSqlSemanticKey = null;
      state.unresolvedSourceTables = [];
      state.mappingPreviewSql = "";
      state.mappingSqlVariant = null;
      state.compiledMappingSql = "";
      state.compiledMappingPreviewSql = "";
      state.compiledMappingContextHash = null;
      state.compiledMappingScriptSql = "";
      state.compiledMappingReady = false;
      state.semanticLevel = null;
      state.pendingAiMappingReviews = [];
    },

    setDrivingTable: (state, action: PayloadAction<{ tableId: string | null }>) => {
      state.agentThreadId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
      state.drivingTableId = action.payload.tableId;
      state.sourceQuerySql = "";
      state.pendingAiMappingReviews = [];
    },

    setRelationships: (state, action: PayloadAction<{ joins: JoinConfig[] }>) => {
      state.agentThreadId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
      state.relationships = action.payload.joins;
      state.sourceQuerySql = "";
      state.pendingAiMappingReviews = [];
    },

    approveRelationshipCandidate: (state, action: PayloadAction<{ id: string }>) => {
      const candidate = state.relationshipCandidates.find((item) => item.id === action.payload.id);
      if (!candidate) return;
      state.relationshipCandidates = state.relationshipCandidates.filter(
        (item) => item.id !== action.payload.id,
      );
      state.relationships.push({
        ...candidate,
        reviewRequired: false,
        locked: false,
        // Preserve semantic provenance after human acceptance. The join is
        // active, while the canvas and FIR feedback can still label it as an
        // AI/semantic suggestion rather than a manually authored rule.
        source: candidate.source ?? "SEMANTIC_VIEW",
      });
      state.sourceQuerySql = "";
    },

    rejectRelationshipCandidate: (state, action: PayloadAction<{ id: string }>) => {
      state.relationshipCandidates = state.relationshipCandidates.filter(
        (item) => item.id !== action.payload.id,
      );
    },

    addDerivedSource: (state, action: PayloadAction<DerivedSource>) => {
      // Saving can return an existing source (identical SQL or overwrite), so upsert by id.
      const idx = state.derivedSources.findIndex((s) => s.id === action.payload.id);
      if (idx === -1) {
        state.derivedSources.push({ ...action.payload, isSelected: false });
      } else {
        state.derivedSources[idx] = {
          ...action.payload,
          isSelected: state.derivedSources[idx].isSelected ?? false,
        };
      }
      state.cacheMetadata.derivedSourcesFetchedAt = null;
    },

    updateDerivedSource: (state, action: PayloadAction<DerivedSource>) => {
      const idx = state.derivedSources.findIndex((s) => s.id === action.payload.id);
      if (idx !== -1) {
        const wasSelected = state.derivedSources[idx].isSelected ?? false;
        state.derivedSources[idx] = {
          ...action.payload,
          isSelected: wasSelected,
        };
        state.derivedSources = hydrateDerivedColumns(state.derivedSources, state.sourceAttributeGroups ?? []);
        if (wasSelected || state.derivedSources.some(source => source.isSelected && source.definitionSourceId === action.payload.id)) {
          state.sqlValidatedSignature = null;
          state.sourceValidation = null;
          state.validationValuesSignature = null;
          state.agentThreadId = null;
          state.agentPhysicalThreadSegment = null;
          state.agentParentMessageId = null;
          state.semanticBundleId = null;
          state.semanticBundleHash = null;
          state.semanticBundleLabel = null;
          state.semanticLevel = null;
          state.semanticStatus = null;
          state.semanticViewName = null;
          state.semanticContextSummary = null;
          state.semanticContextItems = null;
          state.semanticLineage = [];
          state.semanticDatahubContext = null;
          state.datahubStatus = null;
          state.sourceQuerySql = "";
          state.compiledMappingSql = "";
          state.compiledMappingPreviewSql = "";
          state.compiledMappingContextHash = null;
          state.compiledMappingScriptSql = "";
          state.compiledMappingReady = false;
        }
      } else {
        // Saving an edit as a new version returns a new id.
        state.derivedSources.push({ ...action.payload, isSelected: false });
      }
      state.cacheMetadata.derivedSourcesFetchedAt = null;
      state.pendingAiMappingReviews = [];
    },

    removeDerivedSource: (state, action: PayloadAction<{ id: string }>) => {
      if (state.derivedSources.some(source => source.isSelected && source.definitionSourceId === action.payload.id)) return;
      state.derivedSources = state.derivedSources.filter((s) => s.id !== action.payload.id);
      if (state.drivingTableId === action.payload.id) state.drivingTableId = null;
      state.compiledMappingReady = false;
      state.compiledMappingContextHash = null;
    },

    toggleDerivedSource: (state, action: PayloadAction<{ id: string }>) => {
      const deselectingDriver = state.drivingTableId === action.payload.id
        && state.derivedSources.some((source) => source.id === action.payload.id && source.isSelected);
      if (deselectingDriver) state.drivingTableId = null;
      state.compiledMappingReady = false;
      state.compiledMappingContextHash = null;
      state.derivedSources = state.derivedSources.map((source) =>
        source.id === action.payload.id
          ? { ...source, isSelected: !source.isSelected }
          : source
      );
      state.agentThreadId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
      state.semanticBundleId = null;
      state.semanticBundleLabel = null;
      state.semanticLevel = null;
      state.semanticStatus = null;
      state.semanticViewName = null;
      state.semanticContextSummary = null;
      state.semanticContextItems = null;
      state.semanticLineage = [];
      state.semanticDatahubContext = null;
      state.datahubStatus = null;
      state.autoMapStatusMessage = null;
      state.pendingDerivedSourceDraft = null;
      state.derivedSourceDraftRequested = false;
      state.sourceQuerySql = "";
      state.sourceGroupBySql = "";
      state.sourceOrderBySql = "";
      state.sourceQueryModifiers = {};
      state.pendingAiMappingReviews = [];
    },
    clearDerivedSources: (state) => {
      if (state.derivedSources.some((source) => source.id === state.drivingTableId)) state.drivingTableId = null;
      state.compiledMappingReady = false;
      state.compiledMappingContextHash = null;
      state.derivedSources = state.derivedSources.map((source) => ({
        ...source,
        isSelected: false,
      }));
    },
    openPendingDerivedSourceDraft: (state) => {
      if (state.pendingDerivedSourceDraft) {
        state.derivedSourceDraftRequested = true;
      }
    },
    acknowledgePendingDerivedSourceDraft: (state) => {
      state.derivedSourceDraftRequested = false;
    },
    dismissPendingDerivedSourceDraft: (state) => {
      state.pendingDerivedSourceDraft = null;
      state.derivedSourceDraftRequested = false;
    },
    sourceReconciliationAcknowledged: (state) => {
      state.pendingSourceReconciliation = [];
    },
    resetChatSession: (state) => {
      state.chatMessages = [currentAssistantWelcome()];
      state.agentThreadId = null;
      state.agentLogicalConversationId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
    },
    restoreChatSession: (
      state,
      action: PayloadAction<{ messages: ChatMessage[]; logicalConversationId?: string | null }>,
    ) => {
      state.chatMessages = upgradeAssistantWelcome(action.payload.messages);
      // Like reopening a mapping: keep the logical conversation so the agent
      // continues it, and let the backend mint a fresh physical thread.
      state.agentThreadId = null;
      state.agentLogicalConversationId = action.payload.logicalConversationId ?? null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
    },
    hydrateBuilderSession: (state, action: PayloadAction<PersistedSttmBuilderSession>) => {
      state.autoMapRun = null;
      state.sourceDatabases = action.payload.sourceDatabases;
      state.targetDatabases = action.payload.targetDatabases;
      // Restore cache metadata if available, otherwise keep defaults
      if (action.payload.cacheMetadata) {
        state.cacheMetadata = action.payload.cacheMetadata;
      }
      state.sources = action.payload.sources;
      state.targets = action.payload.targets;
      state.sourceInfo = action.payload.sourceInfo;
      state.targetInfo = action.payload.targetInfo;
      state.sourceAttributeGroups = action.payload.sourceAttributeGroups;
      state.targetAttributeGroup = action.payload.targetAttributeGroup;
      state.mappingSuggestions = action.payload.mappingSuggestions;
      state.autoMapOutcome = action.payload.autoMapOutcome ?? null;
      state.chatMessages = upgradeAssistantWelcome(action.payload.chatMessages);
      state.assistantSignals = action.payload.assistantSignals;
      state.assistantInferences = action.payload.assistantInferences;
      state.assistantUnreadCount = action.payload.assistantUnreadCount;
      // Recommendations are server-scoped runtime data. Never restore them from
      // a browser draft because doing so can leak cards across mappings/users.
      state.firRecommendations = [];
      state.firPrimaryQuestion = null;
      state.firRecommendationLoading = false;
      state.firRecommendationCheckpoint = null;
      state.firRecommendationContextKey = null;
      state.mappingIntent = action.payload.mappingIntent;
      state.agentThreadId = action.payload.agentThreadId;
      state.agentLogicalConversationId = action.payload.agentLogicalConversationId ?? null;
      state.agentPhysicalThreadSegment = action.payload.agentPhysicalThreadSegment ?? null;
      state.agentParentMessageId = action.payload.agentParentMessageId;
      state.semanticBundleId = action.payload.semanticBundleId;
      state.semanticBundleHash = action.payload.semanticBundleHash ?? null;
      state.learningContextId = action.payload.learningContextId ?? null;
      state.learningContextHash = action.payload.learningContextHash ?? null;
      state.workspaceContextId = action.payload.workspaceContextId ?? null;
      state.workspaceContextHash = action.payload.workspaceContextHash ?? null;
      state.workspaceContextSnapshotHash =
        action.payload.workspaceContextSnapshotHash ?? null;
      state.workspaceContextPendingSnapshotHash =
        action.payload.workspaceContextPendingSnapshotHash ?? null;
      state.workspaceContextStatus =
        action.payload.workspaceContextStatus ?? "idle";
      state.workspaceContextCacheStatus =
        action.payload.workspaceContextCacheStatus ?? null;
      state.workspaceContextError = action.payload.workspaceContextError ?? null;
      state.semanticBundleLabel = action.payload.semanticBundleLabel;
      state.semanticLevel = action.payload.semanticLevel;
      state.semanticStatus = action.payload.semanticStatus;
      state.semanticViewName = action.payload.semanticViewName;
      state.semanticContextSummary = action.payload.semanticContextSummary;
      state.semanticContextItems = action.payload.semanticContextItems;
      state.semanticLineage = action.payload.semanticLineage;
      state.semanticDatahubContext = action.payload.semanticDatahubContext;
      state.datahubStatus = action.payload.datahubStatus;
      state.pendingDerivedSourceDraft = action.payload.pendingDerivedSourceDraft;
      state.derivedSourceDraftRequested = action.payload.derivedSourceDraftRequested;
      state.drivingTableId = action.payload.drivingTableId;
      state.relationships = action.payload.relationships;
      state.derivedSources = mergeDerivedSourceLists(
        action.payload.derivedSources,
        state.derivedSources.filter(source => !source.id.startsWith("sql-cte:")).map(source => ({...source, isSelected: false})),
      );
      state.sourceFilterSql = action.payload.sourceFilterSql;
      state.sourceFilterGroups = cloneRuleGroups(action.payload.sourceFilterGroups);
      state.sourceQuerySql = action.payload.sourceQuerySql;
      state.sourceGroupBySql = action.payload.sourceGroupBySql;
      state.sourceOrderBySql = action.payload.sourceOrderBySql;
      state.sourceQueryModifiers = action.payload.sourceQueryModifiers ?? {};
      state.mappings = action.payload.mappings;
      state.unassignedSqlExpressions = action.payload.unassignedSqlExpressions ?? [];
      state.selectedMappingIds = action.payload.selectedMappingIds;
      state.pendingManualEditSnapshots = {};
      state.autoMapBlockedByManualEdits = false;
      state.mappingSql = action.payload.mappingSql;
      state.authoredSqlSemanticKey = action.payload.authoredSqlSemanticKey ?? null;
      state.unresolvedSourceTables = action.payload.unresolvedSourceTables ?? [];
      state.mappingPreviewSql = action.payload.mappingPreviewSql;
      state.mappingSqlVariant = action.payload.mappingSqlVariant;
      state.compiledMappingSql = action.payload.compiledMappingSql ?? "";
      state.compiledMappingScriptSql = action.payload.compiledMappingScriptSql ?? "";
      state.compiledMappingReady = action.payload.compiledMappingReady ?? false;
      state.compiledMappingPreviewSql = action.payload.compiledMappingPreviewSql ?? "";
      state.compiledMappingContextHash = action.payload.compiledMappingContextHash ?? null;
      state.sqlValidatedSignature = action.payload.sqlValidatedSignature ?? null;
      state.sourceValidation = action.payload.sourceValidation ?? null;
      state.validationValuesSignature = action.payload.validationValuesSignature ?? null;
      state.isPreProcessModalOpen = action.payload.isPreProcessModalOpen;
      state.activeMappingId = action.payload.activeMappingId;
      state.pendingAiMappingReviews = action.payload.pendingAiMappingReviews;
      state.activeSttmId = action.payload.activeSttmId ?? null;
      state.activeProjectId = action.payload.activeProjectId ?? null;
      state.activeSttmName = action.payload.activeSttmName ?? null;
      state.activeSttmDescription = action.payload.activeSttmDescription ?? null;
      state.activeProjectName = action.payload.activeProjectName ?? null;
      state.activeSnapshotId = action.payload.activeSnapshotId ?? null;
      state.sessionSavedAt = action.payload.sessionSavedAt ?? null;
      state.mappingLoading = false;
      state.chatLoading = false;
      state.autoMapStatusMessage = null;
      state.autoMapProcessingIds = [];
      state.autoMapGroupingEnabled = false;
    },

    setActiveProjectIdentity: (
      state,
      action: { payload: { projectId: string | null; projectName?: string | null } },
    ) => {
      state.activeProjectId = action.payload.projectId;
      state.activeProjectName = action.payload.projectName ?? null;
    },

    resetBuilderForNewMapping: (state) => {
      const sourceDatabases = cloneBranch(state.sourceDatabases).map((database) => ({
        ...database,
        isSelected: false,
        schemas: database.schemas.map((schema) => ({
          ...schema,
          isSelected: false,
          tables: schema.tables.map((table) => ({ ...table, isSelected: false })),
        })),
      }));
      const targetDatabases = cloneBranch(state.targetDatabases).map((database) => ({
        ...database,
        isSelected: false,
        schemas: database.schemas.map((schema) => ({
          ...schema,
          isSelected: false,
          tables: schema.tables.map((table) => ({ ...table, isSelected: false })),
        })),
      }));
      const session = state.session;
      const cacheMetadata = state.cacheMetadata;
      const initialStatus = state.loadState.initial;
      const derivedSources = state.derivedSources.map((source) => ({
        ...source,
        isSelected: false,
      }));
      Object.assign(state, {
        ...initialState,
        autoMapOutcome: null,
        sourceDatabases,
        targetDatabases,
        session,
        cacheMetadata,
        derivedSources,
        loadState: { ...initialLoadState, initial: initialStatus },
      });
    },

    setSourceValidation: (state, action: PayloadAction<SourceValidation>) => {
      if (action.payload.contextSignature === sourcePreparationSignature(state)) state.sourceValidation = action.payload;
    },
    setValidationValuesSignature: (state, action: PayloadAction<{projectId:string;signature:string}>) => {
      if (state.activeProjectId === action.payload.projectId) state.validationValuesSignature = action.payload.signature;
    },
    // UI Mapping Reducers
    saveReviewedJoin: (state, action: PayloadAction<JoinConfig & {recommendationId?:string}>) => {
      const {recommendationId, ...definition} = action.payload;
      const join = {...definition, reviewRequired:false};
      const ids = new Set([join.leftTableId,join.rightTableId]);
      const known = state.sourceDatabases.flatMap(db=>db.schemas.flatMap(schema=>schema.tables));
      for (const table of [...known,...state.sources]) if (ids.has(table.tableId)) {
        table.isSelected = true;
        if (!state.sources.some(item=>item.tableId===table.tableId)) state.sources.push({...table});
      }
      for (const derived of state.derivedSources) if (ids.has(derived.id)) derived.isSelected = true;
      for (const row of state.mappings) for (const suggestion of row.aiSuggestions??[]) {
        if (recommendationId && suggestion.suggestion_id === recommendationId) suggestion.recommendation_status = 'saved';
      }
      const index = state.relationships.findIndex(item => item.id === join.id);
      if (index < 0) state.relationships.push(join);
      else state.relationships[index] = join;
      // Retain authored SQL/filters and every pending mapping edit. The changed
      // graph must be explicitly recompiled, never silently rewritten or run.
      state.semanticDependencySignature = undefined;
      state.compiledMappingReady = false;
      state.compiledMappingContextHash = null;
    },
    selectJoinReviewSources: (state, action: PayloadAction<string[]>) => {
      const ids = new Set(action.payload);
      const known = state.sourceDatabases.flatMap(db => db.schemas.flatMap(schema => schema.tables));
      for (const table of [...known, ...state.sources]) if (ids.has(table.tableId)) {
        table.isSelected = true;
        if (!state.sources.some(source => source.tableId === table.tableId)) state.sources.push({...table});
      }
      state.semanticDependencySignature = undefined;
      state.compiledMappingReady = false;
      state.compiledMappingContextHash = null;
    },
    sheetCandidateRevalidated: (state, action: PayloadAction<{mappingId: string; candidateId: string; signature: string; shared: string; valuesSignature?:string}>) => {
      const row = state.mappings.find(item => item.id === action.payload.mappingId);
      const option = row?.aiCandidates?.find(item => item.candidate_id === action.payload.candidateId)
        ?? (row && action.payload.candidateId === "__current_definition__" ? currentValidationCandidate(row) : null);
      if (!row || !option || !candidatePolicyCompatible(option) || state.mappingLoading || autoMapInputSignature(row) !== action.payload.signature
        || autoMapSharedInputs(state) !== action.payload.shared) return;
      if (action.payload.valuesSignature) state.validationValuesSignature = action.payload.valuesSignature;
      Object.assign(option, refreshCandidateValidation(option));
      const catalog = reviewCatalog(resolveSelectedSourceTables(state), state.derivedSources);
      if (definitionKey(row, catalog) === definitionKey(option, catalog)) {
        row.confidenceScore = candidateConfidence(option);
        row.confidenceReason = option.confidence_reason ?? null;
        if (row.aiCandidates?.includes(option)) row.draftIssues = option.scoring_issues ?? [];
        if (option.validation_status !== "valid") {
          row.status = rowMappingStatus(row);
          row.validation = null;
          row.unmatchedReason = (option.scoring_issues ?? []).map(issue => issue.message).join(" ");
          return;
        }
        row.status = "MAPPED";
        row.validation = validatedRow(row, selectionValidationSignature(state));
        row.transformationClassification = option.transformation_classification ?? null;
        if (action.payload.candidateId !== "__current_definition__") {
          row.selectedAiCandidateId = option.candidate_id;
          row.aiReviewStatus = row.aiReviewStatus ?? "unreviewed";
        }
        row.unmatchedReason = null;
      }
    },
    sheetCandidateInvalidated: (state, action: PayloadAction<{mappingId: string; candidateId: string; signature: string; shared: string; reason: string; category?: CandidateValidationFailure['category']}>) => {
      const row = state.mappings.find(item => item.id === action.payload.mappingId);
      const currentDefinition = row && action.payload.candidateId === "__current_definition__" ? currentValidationCandidate(row) : null;
      const candidate = row?.aiCandidates?.find(item => item.candidate_id === action.payload.candidateId)
        ?? (currentDefinition?.origin !== 'manual' ? currentDefinition : null);
      if (!row || (!candidate && action.payload.candidateId !== "__current_definition__") || state.mappingLoading || autoMapInputSignature(row) !== action.payload.signature
        || autoMapSharedInputs(state) !== action.payload.shared) return;
      if (candidate && !candidatePolicyCompatible(candidate)) return;
      const currentOption = candidate ?? currentDefinition;
      if (currentOption && !candidatePolicyCompatible(currentOption)) return;
      const refreshed = currentOption && refreshCandidateValidation(currentOption, {reason: action.payload.reason, category: action.payload.category ?? 'sql'});
      if (candidate && refreshed) Object.assign(candidate, refreshed);
      const catalog = reviewCatalog(resolveSelectedSourceTables(state), state.derivedSources);
      if (action.payload.candidateId === "__current_definition__" || (candidate && row.selectedAiCandidateId === candidate.candidate_id && definitionKey(row,catalog) === definitionKey(candidate,catalog))) {
        row.status = rowMappingStatus(row);
        if (candidate && refreshed) {
          row.confidenceScore = candidateConfidence(refreshed);
          row.confidenceReason = refreshed.confidence_reason ?? null;
          row.draftIssues = refreshed.scoring_issues ?? [];
        }
        row.validation = refreshed?.validation_status === 'unvalidated' ? null : validatedRow(row, selectionValidationSignature(state), "failed", action.payload.reason, "explicit");
        row.transformationClassification = "unresolved";
        row.unmatchedReason = action.payload.reason;
        state.compiledMappingReady = false;
        state.compiledMappingContextHash = null;
      }
    },
    sheetCandidateValidated: (state, action: PayloadAction<{mappingId: string; candidateId: string; confirm?: boolean; draftOnly?: boolean; signature: string; shared: string; valuesSignature?:string}>) => {
      const row = state.mappings.find(item => item.id === action.payload.mappingId);
      const candidate = row?.aiCandidates?.find(item => item.candidate_id === action.payload.candidateId);
      if (!row || !candidate || !concreteCandidate(candidate) || !candidatePolicyCompatible(candidate) || state.mappingLoading
        || autoMapInputSignature(row) !== action.payload.signature || autoMapSharedInputs(state) !== action.payload.shared) return;
      if (action.payload.draftOnly && action.payload.confirm) return;
      if (action.payload.valuesSignature) state.validationValuesSignature = action.payload.valuesSignature;
      if (!action.payload.draftOnly) {
        Object.assign(candidate, refreshCandidateValidation(candidate));
        if (candidate.validation_status !== "valid") return;
      }
      const before = autoMapInputSignature(row);
      const catalog = reviewCatalog(resolveSelectedSourceTables(state), state.derivedSources);
      const sameDefinition = definitionKey(row, catalog) === definitionKey(candidate, catalog);
      const undo = sameDefinition ? row.aiUndoSnapshot ?? null : aiUndoSnapshot(row);
      const previous = sameDefinition ? null : previousMappingCandidate(row);
      const identities = new Set([definitionKey(candidate, catalog)]);
      const historical = (row.aiCandidates ?? []).filter(option => !candidatePolicyCompatible(option));
      const alternatives = [previous, ...(row.aiCandidates ?? [])].filter((option): option is AutoMapCandidate => {
        if (!option || !concreteCandidate(option) || !candidatePolicyCompatible(option)) return false;
        const key = definitionKey(option, catalog);
        if (identities.has(key)) return false;
        identities.add(key); return true;
      }).slice(0, 3);
      row.aiCandidates = [candidate, ...alternatives, ...historical];
      // Explicit replacement owns this row only; it is not execution approval.
      delete state.pendingManualEditSnapshots[row.id];
      state.autoMapBlockedByManualEdits = Object.keys(state.pendingManualEditSnapshots).length > 0;
      state.pendingAiMappingReviews = state.pendingAiMappingReviews.filter(review => review.mappingId !== row.id);
      Object.assign(row, candidateRowUpdates(candidate), {aiUndoSnapshot: undo,
        aiReviewStatus: action.payload.confirm ? "confirmed" : "unreviewed"});
      if (!action.payload.draftOnly) {
        candidate.validation_status = "valid";
        candidate.validation_errors = [];
        row.status = "MAPPED";
        row.unmatchedReason = null;
        row.validation = validatedRow(row, selectionValidationSignature(state));
      } else if (candidate.validation_status === "invalid") {
        row.validation = validatedRow(row, selectionValidationSignature(state), "failed", row.unmatchedReason ?? undefined, "generation");
      }
      if (action.payload.draftOnly || autoMapInputSignature(row) !== before || candidate.value_binding_ids?.length || candidate.mapping_mode === "attribute") {
        state.compiledMappingReady = false;
        state.compiledMappingContextHash = null;
      }
    },
    sheetCandidateColumnCorrected: (state, action: PayloadAction<{mappingId: string; candidate: AutoMapCandidate}>) => {
      // Offers the corrected copy as one more candidate; applying it still goes through selection and checks.
      const row = state.mappings.find(item => item.id === action.payload.mappingId);
      if (!row || state.mappingLoading) return;
      if (!row.aiCandidates?.some(item => item.candidate_id === action.payload.candidate.candidate_id)) {
        row.aiCandidates = [...(row.aiCandidates ?? []), action.payload.candidate];
      }
    },
    undoSheetSuggestion: (state, action: PayloadAction<string>) => {
      const row = state.mappings.find(item => item.id === action.payload);
      if (!row?.aiUndoSnapshot || state.mappingLoading) return;
      const snapshot = row.aiUndoSnapshot;
      const candidates = row.aiCandidates;
      // A validated candidate is a saved draft choice, never a publish action.
      delete state.pendingManualEditSnapshots[row.id];
      state.autoMapBlockedByManualEdits = Object.keys(state.pendingManualEditSnapshots).length > 0;
      state.pendingAiMappingReviews = state.pendingAiMappingReviews.filter(review => review.mappingId !== row.id);
      Object.assign(row, snapshot, {aiCandidates: candidates, aiUndoSnapshot: null,
        selectedAiCandidateId: snapshot.selectedAiCandidateId ?? null,
        aiReviewStatus: snapshot.aiReviewStatus ?? null});
      state.compiledMappingReady = false;
      state.compiledMappingContextHash = null;
    },
    loadMappingWorkspaceSnapshot: (
      state,
      action: PayloadAction<MappingWorkspaceSnapshot>,
    ) => {
      state.autoMapRun = null;
      const snapshot = action.payload;
      state.sources = snapshot.sources;
      state.targets = snapshot.targets;
      state.sourceAttributeGroups = snapshot.sourceAttributeGroups;
      state.targetAttributeGroup = snapshot.targetAttributeGroup;
      state.mappings = snapshot.mappings;
      state.unassignedSqlExpressions = [];
      state.relationships = snapshot.relationships ?? [];
      state.drivingTableId =
        snapshot.drivingTableId ??
        snapshot.sources.find((table) => table.isSelected)?.tableId ??
        null;
      state.selectedMappingIds = [];
      state.pendingAiMappingReviews = [];
      state.pendingManualEditSnapshots = {};
      state.autoMapBlockedByManualEdits = false;
      state.mappingSuggestions = [];
      state.autoMapGroupingEnabled = false;
      state.loadState.attributes = "success";
      state.activeSttmId = null;
      state.activeProjectId = null;
      state.activeSttmName = null;
      state.activeSttmDescription = null;
      state.activeProjectName = null;
      state.activeSnapshotId = null;
      state.openSttmStatus = 'idle';
      state.openSttmTargetPage = null;
      state.openSttmErrorMessage = null;
      state.openSttmRequestId = null;
      state.firRecommendations = [];
      state.firPrimaryQuestion = null;
      state.firRecommendationCheckpoint = null;
      state.firRecommendationContextKey = null;
    },
    clearOpenSttmNavigation: (state) => {
      state.openSttmTargetPage = null;
      state.openSttmErrorMessage = null;
    },
    initializeMappings: (state, action: PayloadAction<MappingState[]>) => {
      state.mappings = action.payload;
      state.unassignedSqlExpressions = [];
      state.selectedMappingIds = [];
      state.pendingAiMappingReviews = [];
      state.pendingManualEditSnapshots = {};
      state.autoMapBlockedByManualEdits = false;
    },
    ensureTargetMappings: (state, action: PayloadAction<MappingState[]>) => {
      const selectedTarget = state.targetAttributeGroup && resolveSelectedTargetTable(state);
      if (selectedTarget && state.targetAttributeGroup &&
          sqlIdentifierKey(selectedTarget.qualifiedName) === sqlIdentifierKey(state.targetAttributeGroup.qualifiedName)) {
        const imported = state.mappings.filter(row => row.id.startsWith('upload:'));
        const unassigned: MappingState[] = [];
        const reconciled = reconcileUploadedTargets(state.mappings, action.payload, hasMappingDefinition, unassigned);
        const known = new Set(state.unassignedSqlExpressions?.map(row => row.id));
        if (unassigned.length) state.unassignedSqlExpressions.push(...unassigned.filter(row => !known.has(row.id)));
        if (reconciled !== state.mappings) {
          const retainUploadSql = selectAuthoredSqlIsCurrent(state);
          state.mappings = reconciled;
          if (retainUploadSql) {
            const sameProjection = imported.every(row => reconciled.some(next => next.id === row.id
              && sqlIdentifierKey(next.targetSqlName || next.targetColumn) === sqlIdentifierKey(row.targetSqlName || row.targetColumn)));
            state.authoredSqlSemanticKey = sameProjection ? authoredSqlKeyFromState(state) : null;
          }
          const retained = new Set(reconciled.map(row => row.id));
          state.selectedMappingIds = state.selectedMappingIds.filter(id => retained.has(id));
        }
      }
      state.mappings.push(...missingTargetMappings(state.mappings, action.payload));
    },
    editUnassignedSqlExpression: (state, action: PayloadAction<{id: string; expression: string}>) => {
      const row = state.unassignedSqlExpressions.find(item => item.id === action.payload.id);
      if (!row) return;
      row.expression = action.payload.expression;
      row.mappingMode = 'source';
      row.sourceColumn = null;
      row.sourceColumns = [];
      row.sourceDependencies = [];
      row.nlRule = null;
      row.selectedFirmValueNames = undefined;
      row.rule = 'Custom';
      row.constantValue = null;
      row.attributeName = null;
    },
    omitUnassignedSqlExpression: (state, action: PayloadAction<string>) => {
      state.unassignedSqlExpressions = state.unassignedSqlExpressions.filter(row => row.id !== action.payload);
    },
    assignUnassignedSqlExpression: (state, action: PayloadAction<{id: string; targetId: string}>) => {
      const source = state.unassignedSqlExpressions.find(row => row.id === action.payload.id);
      const index = state.mappings.findIndex(row => row.id === action.payload.targetId);
      const target = state.mappings[index];
      if (!source || !target || hasMappingDefinition(target) || !hasMappingDefinition(source)) return;
      const contract = state.targetAttributeGroup;
      if (!contract || sqlIdentifierKey(contract.qualifiedName) !== sqlIdentifierKey(resolveSelectedTargetTable(state)?.qualifiedName ?? '')
          || !contract.columns.some(column => column.name === target.targetColumn)) return;
      state.mappings[index] = {...bindImportedExpression(source, target), id: target.id, status: 'MAPPED'};
      state.unassignedSqlExpressions = state.unassignedSqlExpressions.filter(row => row.id !== source.id);
      state.authoredSqlSemanticKey = null;
      state.sqlValidatedSignature = null;
    },
    updateMapping: (
      state,
      action: PayloadAction<{
        id: string;
        updates: Partial<MappingState>;
        options?: { skipDirtyTracking?: boolean };
      }>,
    ) => {
      const mapping = state.mappings.find((m) => m.id === action.payload.id);
      if (!mapping) return;

      const changed = Object.entries(action.payload.updates).some(
        ([key, value]) => !Object.is(mapping[key as keyof MappingState], value),
      );
      if (!changed) return;

      if (!action.payload.options?.skipDirtyTracking) {
        captureManualEditSnapshot(state, mapping);
      }

      Object.assign(mapping, action.payload.updates);
      if (!action.payload.options?.skipDirtyTracking && mapping.aiCandidates?.length) {
        mapping.aiReviewStatus = "edited";
        mapping.selectedAiCandidateId = null;
      }
    },
    cancelPendingManualMappingEdits: (state) => {
      Object.entries(state.pendingManualEditSnapshots).forEach(([id, snapshot]) => {
        const index = state.mappings.findIndex((mapping) => mapping.id === id);
        if (index < 0) return;
        state.mappings[index] = cloneMappingSnapshot(snapshot);
      });
      state.pendingManualEditSnapshots = {};
      state.autoMapBlockedByManualEdits = false;
      state.selectedMappingIds = [];
    },
    commitPendingManualMappingEdits: (state) => {
      Object.keys(state.pendingManualEditSnapshots).forEach((id) => {
        if (state.autoMapRun) state.autoMapRun.manualEditsDuringRun = [...new Set([...(state.autoMapRun.manualEditsDuringRun ?? []), id])];
        state.pendingAiMappingReviews = (state.pendingAiMappingReviews ?? []).filter(review => review.mappingId !== id);
        const mapping = state.mappings.find((item) => item.id === id);
        if (!mapping) return;
        if (rowValidationIsCurrent(mapping, selectionValidationSignature(state))) {
          if (!mapping.aiCandidates?.length) {
            mapping.confidenceScore = null;
            mapping.confidenceReason = 'Manually mapped and saved by the user.';
          }
          mapping.manuallySaved = true;
          if (mapping.aiCandidates?.length) mapping.aiReviewStatus = "confirmed";
          mapping.manuallyEditedAfterAutoMap = false;
        } else {
          // Saving an incomplete definition preserves human ownership, not approval.
          mapping.manuallySaved = true;
          mapping.manuallyEditedAfterAutoMap = true;
          if (mapping.aiCandidates?.length) mapping.aiReviewStatus = "edited";
        }
      });
      state.pendingManualEditSnapshots = {};
      state.autoMapBlockedByManualEdits = false;
      state.autoMapGroupingEnabled =
        state.autoMapGroupingEnabled
        || state.mappings.some(
          (mapping) => mapping.manuallySaved || typeof mapping.confidenceScore === 'number',
        );
    },
    stageDeepTransformationReview: (state, action: PayloadAction<{target: string; expression: string}>) => {
      const {target, expression} = action.payload;
      const allowed = state.mappings.filter(row => row.targetColumn === target
        || sqlIdentifierKey(row.targetSqlName || row.targetColumn) === sqlIdentifierKey(target));
      if (allowed.length !== 1 || !isStructuredSqlExpression(expression)) return;
      const row = allowed[0];
      if (state.pendingManualEditSnapshots[row.id]) return;
      state.pendingAiMappingReviews = [{
        mappingId: row.id,
        targetColumn: row.targetColumn,
        sourceAttributes: [],
        candidateSourceAttributes: [],
        confidenceScore: 0,
        preprocessingRule: expression,
        preprocessingRuleType: "Custom",
        artifactType: "deep_transformation_rule",
        autoMapInputSignature: autoMapRevisionHash(autoMapInputSignature(row)),
      }, ...state.pendingAiMappingReviews.filter(review => review.mappingId !== row.id)];
    },
    applyPendingAiMappingReview: (state, action: PayloadAction<AiReviewValueProof | undefined>) => {
      const review = state.pendingAiMappingReviews[0];
      if (!review) return;
      const mapping = state.mappings.find(item => item.id === review.mappingId);
      if (!mapping || state.pendingManualEditSnapshots[mapping.id] || !autoMapReviewIsApplicable(mapping, review) || !autoMapReviewIsCurrent(state, mapping, review)
          || !autoMapReviewValueProofIsCurrent(state, review, action.payload)) {
        state.errorState.autoMap = "Proposal held: it is unresolved, is not executable, or its original row/Value revision could not be verified. The existing mapping was preserved; rerun Auto-map with the current inputs.";
        return;
      }
      state.errorState.autoMap = undefined;
      applyMappingSuggestion(mapping, review);
      mapping.validation = null;
      state.sqlValidatedSignature = null;
      state.compiledMappingReady = false;
      mapping.learningOrigin = {kind: "assistant_apply", requestId: review.generatedByRequestId ?? null,
        artifactType: review.artifactType ?? null};
      state.pendingAiMappingReviews = state.pendingAiMappingReviews.slice(1);
      state.selectedMappingIds = state.selectedMappingIds.filter(id => id !== review.mappingId);
    },
    skipPendingAiMappingReview: (state) => {
      state.pendingAiMappingReviews = state.pendingAiMappingReviews.slice(1);
    },
    applyAllPendingAiMappingReviews: (state, action: PayloadAction<AiReviewValueProof | undefined>) => {
      const applied = new Set<string>();
      for (const review of state.pendingAiMappingReviews) {
        const mapping = state.mappings.find(item => item.id === review.mappingId);
        if (!mapping || !autoMapReviewIsApplicable(mapping, review) || !autoMapReviewIsCurrent(state, mapping, review)
            || !autoMapReviewValueProofIsCurrent(state, review, action.payload)) continue;
        applyMappingSuggestion(mapping, review);
        mapping.learningOrigin = {kind: "assistant_apply", requestId: review.generatedByRequestId ?? null,
          artifactType: review.artifactType ?? null};
        applied.add(review.mappingId);
      }
      state.pendingAiMappingReviews = state.pendingAiMappingReviews.filter(review => !applied.has(review.mappingId));
      state.selectedMappingIds = state.selectedMappingIds.filter(id => !applied.has(id));
      if (state.pendingAiMappingReviews.length)
        state.errorState.autoMap = "Some proposals were held because they are unresolved, are not executable, or their original input revisions could not be verified. Existing mappings were preserved.";
      else state.errorState.autoMap = undefined;
    },
    toggleMappingSelection: (state, action: PayloadAction<{ id: string }>) => {
      const idx = state.selectedMappingIds.indexOf(action.payload.id);
      if (idx >= 0) {
        state.selectedMappingIds.splice(idx, 1);
      } else {
        state.selectedMappingIds.push(action.payload.id);
      }
    },
    selectAllMappings: (state, action: PayloadAction<{ ids: string[]; select: boolean }>) => {
      if (action.payload.select) {
        state.selectedMappingIds = Array.from(new Set([...state.selectedMappingIds, ...action.payload.ids]));
      } else {
        state.selectedMappingIds = state.selectedMappingIds.filter((id) => !action.payload.ids.includes(id));
      }
    },
    bulkMarkMapped: (state, action: PayloadAction<{ ids: string[] }>) => {
      state.mappings.forEach((mapping) => {
        if (action.payload.ids.includes(mapping.id) && mapping.sourceColumn) {
          captureManualEditSnapshot(state, mapping);
          mapping.status = "MAPPED";
        }
      });
      state.selectedMappingIds = [];
    },
    bulkClearMappings: (state, action: PayloadAction<{ ids: string[] }>) => {
      const idSet = new Set(action.payload.ids);
      state.mappings.forEach((mapping) => {
        if (!idSet.has(mapping.id)) return;
        captureManualEditSnapshot(state, mapping);
        const preservedConfidenceScore = mapping.confidenceScore ?? null;
        const preservedConfidenceReason = mapping.confidenceReason ?? null;
        const hadConfidence = typeof preservedConfidenceScore === 'number';
        mapping.sourceColumn = null;
        mapping.sourceColumns = [];
        mapping.sourceType = null;
        mapping.expression = null;
        mapping.nlRule = null;
        mapping.validation = null;
        mapping.mappingMode = "source";
        mapping.constantValue = null;
        mapping.attributeName = null;
        mapping.rule = "Direct";
        mapping.status = "UNMAPPED";
        mapping.selectedAiCandidateId = null;
        mapping.aiReviewStatus = mapping.aiCandidates?.length ? "edited" : null;
        // Keep confidence / group position until the user Saves or Cancels.
        mapping.confidenceScore = preservedConfidenceScore;
        mapping.confidenceReason = preservedConfidenceReason;
        mapping.manuallyEditedAfterAutoMap = hadConfidence || Boolean(mapping.manuallySaved);
        mapping.candidateSourceColumns = [];
        mapping.unmatchedReason = null;
        mapping.aiSuggestedRule = null;
        mapping.aiSuggestedRuleType = null;
        mapping.usedInferenceIds = [];
        mapping.usedRecommendationIds = [];
        mapping.usedLearningIds = [];
        mapping.sourceDependencies = [];
        mapping.valueBindingIds = [];
        mapping.transformationClassification = null;
        mapping.precedentDecision = null;
        mapping.precedentMappingId = null;
        mapping.overrideEvidence = [];
        if (!mapping.descriptionEdited) {
          mapping.description = null;
        }
      });
      state.selectedMappingIds = [];
    },
    setPreProcessModalOpen: (
      state,
      action: PayloadAction<{ open: boolean; mappingId?: string | null }>
    ) => {
      state.isPreProcessModalOpen = action.payload.open;
      if (action.payload.open && action.payload.mappingId) {
        state.activeMappingId = action.payload.mappingId;
      } else if (!action.payload.open) {
        state.activeMappingId = null;
      }
    },
    setMappingSql: (state, action: PayloadAction<{ sql: string }>) => {
      state.mappingSql = action.payload.sql;
      // SQL written now is authored against the current workspace.
      state.authoredSqlSemanticKey = action.payload.sql.trim()
        ? authoredSqlKeyFromState(state)
        : null;
    },
    setMappingPreviewSql: (state, action: PayloadAction<{ sql: string }>) => {
      state.mappingPreviewSql = action.payload.sql;
    },
    setMappingSqlVariant: (
      state,
      action: PayloadAction<{ variant: "original" | "optimized" | null }>,
    ) => {
      state.mappingSqlVariant = action.payload.variant;
    },
    setPublishedMappingIdentity: (
      state,
      action: PayloadAction<{
        projectId: string;
        sttmId: string;
        sttmName: string;
        projectName: string | null;
        snapshotId?: string | null;
      }>,
    ) => {
      state.activeProjectId = action.payload.projectId;
      state.activeSttmId = action.payload.sttmId;
      state.activeSttmName = action.payload.sttmName;
      state.activeProjectName = action.payload.projectName;
      if (action.payload.snapshotId) state.activeSnapshotId = action.payload.snapshotId;
    },
    setCompiledMappingResult: (
      state,
      action: PayloadAction<{
        generatedSql: string;
        previewSql: string;
        contextHash: string;
        scriptSql?: string | null;
        ready?: boolean;
        explainValidated?: boolean;
        validatedRows?: Array<{id:string;definitionSignature:string}>;
        validationContext?: string;
      }>,
    ) => {
      state.compiledMappingSql = action.payload.generatedSql;
      state.compiledMappingScriptSql = action.payload.scriptSql ?? "";
      state.compiledMappingReady = action.payload.ready ?? false;
      state.compiledMappingPreviewSql = action.payload.previewSql;
      state.compiledMappingContextHash = action.payload.contextHash;
      state.compiledMappingDisplayKey = compiledSqlDisplayKey(state);
      if (action.payload.explainValidated && action.payload.ready && action.payload.validationContext === selectionValidationSignature(state)) {
        for (const proof of action.payload.validatedRows ?? []) {
          const row = state.mappings.find(item => item.id === proof.id);
          if (!row) continue;
          const validation = validatedRow(row, action.payload.validationContext);
          if (completeMappingDefinition(row) && proof.definitionSignature === validation.definitionSignature) row.validation = validation;
        }
      }
    },
    setSqlValidatedSignature: (state, action: PayloadAction<string | null>) => {
      state.sqlValidatedSignature = action.payload;
    },
    applyParsedSqlWorkspace: (
      state,
      action: PayloadAction<ParsedSqlWorkspaceApplyPayload>,
    ) => {
      const sourceFqns = new Set(action.payload.sourceTableFqns.map(sqlIdentifierKey));
      const targetFqn = action.payload.targetTableFqn?.toUpperCase()
        ?? (action.payload.preserveMappingRows ? state.targets.find((table) => table.isSelected)?.qualifiedName.toUpperCase() : null);
      if (sqlIdentifierKey(state.targetAttributeGroup?.qualifiedName ?? '') !== sqlIdentifierKey(targetFqn ?? '')) {
        state.targetAttributeGroup = null;
      }
      const sourcePlaceholders: TableNode[] = action.payload.sourceTableFqns
        .filter(
          (qualifiedName) =>
            !state.sources.some(
              (table) => sqlIdentifierKey(table.qualifiedName) === sqlIdentifierKey(qualifiedName),
            ),
        )
        .map((qualifiedName) => ({
          tableId: qualifiedName,
          tableName: qualifiedName.split(".").pop() ?? qualifiedName,
          qualifiedName,
          isSelected: true,
          tag: "Source",
          rows: "--",
          columns: 0,
          columnItems: [],
        }));
      state.sources = [...state.sources.map((table) => ({
        ...table,
        isSelected: sourceFqns.has(sqlIdentifierKey(table.qualifiedName)),
      })), ...sourcePlaceholders];
      const instances = action.payload.sourceInstances ?? [];
      if (instances.length) {
        const represented = new Set(instances.map(item => sqlIdentifierKey(item.qualifiedName)));
        const physical = state.sources.filter(table => !table.tableId.startsWith("sql-instance:"));
        state.sources = [
          ...physical.map(table => ({...table, isSelected: table.isSelected && !represented.has(sqlIdentifierKey(table.qualifiedName))})),
          ...instances.map(instance => {
            const template = physical.find(table => sqlIdentifierKey(table.qualifiedName) === sqlIdentifierKey(instance.qualifiedName));
            return {...template, tableId: instance.relationId, qualifiedName: instance.qualifiedName,
              tableName: instance.qualifiedName.split(".").pop() ?? instance.qualifiedName,
              isSelected: true, tag: template?.tag ?? "Source", rows: template?.rows ?? "--", columns: template?.columns ?? 0};
          }),
        ];
      } else {
        state.sources = state.sources.filter(table => !table.tableId.startsWith("sql-instance:"));
      }
      const targetPlaceholder: TableNode[] =
        action.payload.targetTableFqn &&
        !state.targets.some(
          (table) =>
            table.qualifiedName.toUpperCase() ===
            action.payload.targetTableFqn!.toUpperCase(),
        )
          ? [{
              tableId: action.payload.targetTableFqn,
              tableName:
                action.payload.targetTableFqn.split(".").pop() ??
                action.payload.targetTableFqn,
              qualifiedName: action.payload.targetTableFqn,
              isSelected: true,
              tag: "Target",
              rows: "--",
              columns: action.payload.mappings.length,
              columnItems: [],
            }]
          : [];
      state.targets = [...state.targets.map((table) => ({
        ...table,
        isSelected: targetFqn === table.qualifiedName.toUpperCase(),
      })), ...targetPlaceholder];
      for (const database of state.sourceDatabases) {
        for (const schema of database.schemas) {
          for (const table of schema.tables) {
            table.isSelected = sourceFqns.has(sqlIdentifierKey(table.qualifiedName));
          }
        }
      }
      for (const database of state.targetDatabases) {
        for (const schema of database.schemas) {
          for (const table of schema.tables) {
            table.isSelected = targetFqn === table.qualifiedName.toUpperCase();
          }
        }
      }
      state.relationships = action.payload.relationships;
      if (!action.payload.preserveMappingRows) {
        state.mappings = action.payload.mappings;
        state.unassignedSqlExpressions = [];
        state.selectedMappingIds = [];
      }
      state.sourceFilterSql = action.payload.filterSql;
      state.sourceQueryModifiers = action.payload.queryModifiers ?? {};
      state.sourceFilterGroups = [];
      state.sourceGroupBySql = action.payload.groupBySql ?? "";
      state.sourceOrderBySql = action.payload.orderBySql ?? "";
      // The Selection preview is regenerated from the imported relation graph.
      state.sourceQuerySql = action.payload.sourceQuerySql ?? "";
      state.unresolvedSourceTables = action.payload.unresolvedSourceTables ?? [];
      const payloadDerivedIds = new Set(
        action.payload.derivedSources.map((item) => item.id ?? `sql-cte:${item.name}`),
      );
      state.derivedSources = [
        // Relations from a previous workspace stay available but no longer
        // participate in the uploaded mapping.
        ...state.derivedSources
          .filter((source) => !payloadDerivedIds.has(source.id))
          .map((source) => ({ ...source, isSelected: false })),
        ...action.payload.derivedSources.map((item) => {
          const previous = item.preserveExistingDefinition
            ? state.derivedSources.find(source => source.id === item.id && source.sqlText === item.sqlText)
            : undefined;
          if (previous) return { ...previous, isSelected: item.isSelected ?? true };
          return {
          id: item.id ?? `sql-cte:${item.name}`,
          sourceName: item.name,
          isSelected: item.isSelected ?? true,
          sqlText: item.sqlText ?? undefined,
          definitionSourceId: item.definitionSourceId,
          definitionSql: item.definitionSql ?? undefined,
          queryScope: item.queryScope,
          parentDerivedSourceIds: item.parentDerivedSourceIds ?? [],
          derivedSourceIds: item.parentDerivedSourceIds ?? [],
          drivingTableId: item.drivingTableId,
          purpose: item.purpose ?? undefined,
          businessDescription: item.candidateReasons?.length
            ? item.candidateReasons.join("; ")
            : undefined,
          outputColumns: item.outputColumns ?? [],
          baseSourceTables: (item.inputTables ?? [])
            .map(qualifiedTableRefOrNull)
            .filter((table): table is TableRef => Boolean(table)),
          tableIds: item.inputTables ?? [],
          selectedColumnsByTable: {},
          joins: item.joins ?? [],
          filters: item.filters ?? [],
          columns: (item.outputColumns ?? [])
            .map((column) => ({
              name: String(column.name ?? column.column_name ?? "").trim(),
              type: String(
                column.data_type ?? column.dataType ?? column.type ?? "—",
              ),
            }))
            .filter((column) => Boolean(column.name)),
          };
        }),
      ];
      const payloadDriving = action.payload.drivingTableId ?? null;
      state.derivedSources = hydrateDerivedColumns(state.derivedSources, state.sourceAttributeGroups ?? []);
      const drivingIsAvailable = Boolean(payloadDriving) && (
        state.sources.some((table) =>
          table.isSelected && table.tableId.toUpperCase() === payloadDriving!.toUpperCase())
        || state.derivedSources.some((source) => source.isSelected && source.id === payloadDriving)
      );
      state.drivingTableId = drivingIsAvailable
        ? state.sources.find((table) =>
            table.tableId.toUpperCase() === payloadDriving!.toUpperCase())?.tableId ?? payloadDriving
        : action.payload.sourceTableFqns
            .map((fqn) => state.sources.find((table) =>
              table.isSelected && table.qualifiedName.toUpperCase() === fqn.toUpperCase())?.tableId)
            .find(Boolean)
          ?? null;
      if (!action.payload.preserveMappingRows) {
        state.mappingSql = action.payload.sql;
        state.mappingPreviewSql = action.payload.sql;
      }
      state.authoredSqlSemanticKey = !action.payload.preserveMappingRows && action.payload.sql.trim()
        ? authoredSqlKeyFromState(state)
        : null;
      state.mappingSqlVariant = null;
      state.compiledMappingSql = "";
      state.compiledMappingPreviewSql = "";
      state.compiledMappingContextHash = null;
      state.compiledMappingScriptSql = "";
      state.compiledMappingReady = false;
      state.pendingAiMappingReviews = [];
      state.agentThreadId = null;
      state.agentLogicalConversationId = null;
      state.agentPhysicalThreadSegment = null;
      state.agentParentMessageId = null;
    },
  },

  extraReducers: (builder) => {
    // ── fetchDatabases ──
    builder
      .addCase(fetchDatabases.pending, (state) => {
        state.loadState.initial = "loading";
        state.errorState.initial = undefined;
      })
      .addCase(fetchDatabases.fulfilled, (state, action) => {
        const branch: DatabaseNode[] = action.payload.databases.map(
          (db: { database_name: string }) => ({
            dbId: db.database_name,
            dbName: db.database_name,
            dbType: "SNOWFLAKE",
            connectionId: db.database_name,
            isSelected: false,
            schemas: [],
            schemasLoaded: false,
          })
        );
        state.sourceDatabases = branch;
        state.targetDatabases = cloneBranch(branch);
        state.session = action.payload.session;
        state.cacheMetadata.databasesFetchedAt = action.payload.fetchedAt;
        state.loadState.initial = "success";
      })
      .addCase(fetchDatabases.rejected, (state, action) => {
        state.loadState.initial = "error";
        state.errorState.initial = action.payload as string;
        state.sourceDatabases = [];
        state.targetDatabases = [];
      });

    builder.addCase(fetchDerivedSources.pending, (state) => {
      state.loadState.derivedSources = "loading";
    });
    builder.addCase(fetchDerivedSources.rejected, (state, action) => {
      state.loadState.derivedSources = action.meta.condition ? "success" : "error";
    });
    builder.addCase(fetchDerivedSources.fulfilled, (state, action) => {
      state.loadState.derivedSources = "success";
      state.derivedSources = mergeDerivedSourceLists(
        state.derivedSources,
        action.payload.derivedSources.map((source: DerivedSource) => ({
          ...source,
          isSelected: source.isSelected ?? false,
        })),
      );
      state.cacheMetadata.derivedSourcesFetchedAt = action.payload.fetchedAt;
      state.cacheMetadata.derivedSourcesScope = "all";
      state.derivedSources = hydrateDerivedColumns(state.derivedSources, state.sourceAttributeGroups);
    });

    // ── fetchSchemas ──
    builder
      .addCase(fetchSchemas.pending, (state, action) => {
        const key = `${action.meta.arg.type}:${action.meta.arg.dbId}`;
        state.loadState.schemasByDb[key] = "loading";
        state.errorState.schemasByDb[key] = undefined;
      })
      .addCase(fetchSchemas.fulfilled, (state, action) => {
        const { type, dbId, schemas } = action.payload;
        const key = `${type}:${dbId}`;
        const branch = type === "source" ? state.sourceDatabases : state.targetDatabases;
        const db = branch.find((d) => d.dbId === dbId);
        if (db) {
          db.schemas = schemas.map((s: { schema_name: string }) => ({
            schemaId: `${dbId}:${s.schema_name}`,
            schemaName: s.schema_name,
            isSelected: false,
            tables: [],
            tablesLoaded: false,
          }));
          db.schemasLoaded = true;
        }
        state.loadState.schemasByDb[key] = "success";
      })
      .addCase(fetchSchemas.rejected, (state, action) => {
        const p = action.payload as { type: string; dbId: string; message: string };
        const key = `${p.type}:${p.dbId}`;
        state.loadState.schemasByDb[key] = "error";
        state.errorState.schemasByDb[key] = p.message;
      });

    // ── fetchTables ──
    builder
      .addCase(fetchTables.pending, (state, action) => {
        const key = `${action.meta.arg.type}:${action.meta.arg.schemaId}`;
        state.loadState.tablesBySchema[key] = "loading";
        state.errorState.tablesBySchema[key] = undefined;
      })
      .addCase(fetchTables.fulfilled, (state, action) => {
        if (!action.payload) return;
        const { type, dbId, schemaId, tables: rawTables, cached } = action.payload;
        const key = `${type}:${schemaId}`;
        const [databaseName, schemaName] = schemaId.split(":", 2);

        const branch = type === "source" ? state.sourceDatabases : state.targetDatabases;
        const selectedBeforeLoad = new Map(
          (type === "source"
            ? resolveSelectedSourceTables(state)
            : state.targets.filter((table) => table.isSelected)
          ).map((table) => [table.tableId.startsWith('sql-instance:') ? table.tableId : sqlIdentifierKey(table.qualifiedName), table]),
        );
        const db = branch.find((d) => d.dbId === dbId);

        if (!cached && rawTables && db) {
          const schema = db.schemas.find((s) => s.schemaId === schemaId);
          if (schema) {
            const previousTables = schema.tables;
            schema.tables = rawTables.map(
              (t: { table_name: string; row_count?: number | null; column_count?: number }) => {
                const qualifiedName = `${databaseName}.${schemaName}.${t.table_name}`;
                const existing = previousTables.find((item) => item.qualifiedName === qualifiedName);
                const hydrated = selectedBeforeLoad.get(sqlIdentifierKey(qualifiedName));
                return {
                  tableId: qualifiedName,
                  tableName: t.table_name,
                  qualifiedName,
                  isSelected: existing?.isSelected ?? Boolean(hydrated?.isSelected),
                  tag: type === "source" ? "Source" : "Target",
                  rows:
                    t.row_count !== null && t.row_count !== undefined
                      ? String(t.row_count)
                      : "--",
                  columns: t.column_count && t.column_count > 0 ? t.column_count : Math.max(existing?.columns ?? 0, hydrated?.columns ?? 0),
                  columnItems: existing?.columnItems?.length ? existing.columnItems : hydrated?.columnItems ?? [],
                };
              },
            );
            schema.tablesLoaded = true;
          }
        }

        // Set active selection + flat list
        branch.forEach((d) => {
          const isActiveDb = d.dbId === dbId;
          d.isSelected = isActiveDb;
          d.schemas.forEach((s) => {
            s.isSelected = isActiveDb && s.schemaId === schemaId;
          });
        });

        const activeSchema = db?.schemas.find((s) => s.schemaId === schemaId);
        const flatTables = activeSchema?.tables.map((t) => ({ ...t })) ?? [];

        if (type === "source") {
          const selectedOutsideActiveSchema = [...selectedBeforeLoad.values()].filter(
            (table) =>
              table.isSelected &&
              (table.tableId.startsWith('sql-instance:') || !flatTables.some(
                (candidate) =>
                  sqlIdentifierKey(candidate.qualifiedName) === sqlIdentifierKey(table.qualifiedName),
              )),
          );
          const represented = new Set(selectedOutsideActiveSchema.filter(table => table.tableId.startsWith('sql-instance:'))
            .map(table => sqlIdentifierKey(table.qualifiedName)));
          state.sources = [...flatTables.map(table => ({...table,
            isSelected: table.isSelected && !represented.has(sqlIdentifierKey(table.qualifiedName))})), ...selectedOutsideActiveSchema];
          state.sourceInfo = { dbName: databaseName, schemaName };
        } else {
          const selectedTarget = [...selectedBeforeLoad.values()].find((table) => table.isSelected);
          state.targets =
            selectedTarget &&
            !flatTables.some(
              (candidate) =>
                sqlIdentifierKey(candidate.qualifiedName) === sqlIdentifierKey(selectedTarget.qualifiedName),
            )
              ? [...flatTables, selectedTarget]
              : flatTables;
          state.targetInfo = { dbName: databaseName, schemaName };
          // A catalog listing may finish after the selected target's column
          // request. Keep that current contract instead of blanking it again.
          if (!selectedTarget || state.targetAttributeGroup?.qualifiedName !== selectedTarget.qualifiedName) {
            state.targetAttributeGroup = null;
          }
          state.mappingSuggestions = [];
          state.agentThreadId = null;
          state.agentPhysicalThreadSegment = null;
          state.agentParentMessageId = null;
        }

        state.loadState.tablesBySchema[key] = "success";
      })
      .addCase(fetchTables.rejected, (state, action) => {
        const p = action.payload as { type: string; schemaId: string; message: string };
        const key = `${p.type}:${p.schemaId}`;
        state.loadState.tablesBySchema[key] = "error";
        state.errorState.tablesBySchema[key] = p.message;
      });

    builder.addCase(fetchSelectedTableCounts.fulfilled, (state, action) => {
      if (action.payload.sttmId !== state.activeSttmId) return;
      for (const table of [...state.sources, ...state.targets]) {
        const count = action.payload.counts.find(item => sqlIdentifierKey(item.name) === sqlIdentifierKey(table.qualifiedName));
        if (count) { table.rows = count.rows; if (count.columns > 0) table.columns = count.columns; }
      }
    });

    // ── fetchAttributes ──
    builder
      .addCase(fetchAttributes.pending, (state, action) => {
        state.attributePendingRequests[action.meta.requestId] = true;
        state.loadState.attributes = "loading";
        state.attributeRequestIds[action.meta.arg.side] = action.meta.requestId;
        if (action.meta.arg.side === "target") {
          state.errorState.attributes = undefined;
        }
      })
      .addCase(fetchAttributes.fulfilled, (state, action) => {
        delete state.attributePendingRequests[action.meta.requestId];
        state.loadState.attributes = Object.keys(state.attributePendingRequests).length ? "loading" : "idle";
        if (!action.payload) return;
        const { side, groups, sttmId } = action.payload;
        if (sttmId !== state.activeSttmId) return;
        groups.forEach(group => { delete state.attributeErrors[group.qualifiedName]; });
        state.errorState.attributes = undefined;
        // Source metadata is hydrated incrementally. A later request can cover
        // newly selected tables while an earlier request is still running, so
        // both valid result sets must be merged. Target selection remains
        // single-valued and keeps stale-response protection.
        if (
          side === "target"
          && state.attributeRequestIds[side] !== action.meta.requestId
        ) return;
        if (side === "source") {
          const mergedGroups = new Map(
            state.sourceAttributeGroups.map((group) => [group.qualifiedName, group]),
          );
          for (const group of groups) {
            mergedGroups.set(group.qualifiedName, group);
          }
          state.sourceAttributeGroups = Array.from(mergedGroups.values());
          state.sources = mergeColumnsIntoTables(state.sources, groups);
          mergeColumnsIntoBranch(state.sourceDatabases, groups);
          state.derivedSources = hydrateDerivedColumns(state.derivedSources, state.sourceAttributeGroups);
        } else {
          state.targetAttributeGroup = groups[0] ?? null;
          state.targets = mergeColumnsIntoTables(state.targets, groups);
          mergeColumnsIntoBranch(state.targetDatabases, groups);
        }
        state.attributeRequestIds[side] = null;
        state.loadState.attributes = Object.keys(state.attributePendingRequests).length ? "loading" : "success";
      })
      .addCase(fetchAttributes.rejected, (state, action) => {
        delete state.attributePendingRequests[action.meta.requestId];
        state.loadState.attributes = Object.keys(state.attributePendingRequests).length ? "loading" : "idle";
        const side = action.meta.arg.side;
        if (
          side === "target"
          && state.attributeRequestIds[side] !== action.meta.requestId
        ) return;
        state.attributeRequestIds[side] = null;
        state.loadState.attributes = Object.keys(state.attributePendingRequests).length ? "loading" : "idle";
        const failure = action.payload as {sttmId: string | null; message: string} | undefined;
        if (failure?.sttmId !== state.activeSttmId) return;
        action.meta.arg.qualifiedNames.forEach(name => { state.attributeErrors[name] = failure?.message ?? 'Columns unavailable'; });
        state.errorState.attributes = undefined;
      });

    // ── fetchRelationships ──
    builder
      .addCase(fetchRelationships.pending, (state, action) => {
        state.loadState.relationships = "loading";
        state.relationshipRequestId = action.meta.requestId;
        state.relationshipScopeKey = JSON.stringify([state.activeSttmId ?? null, state.activeProjectId ?? null,
          resolveSelectedSourceTables(state).map((table) => table.qualifiedName).sort(),
          state.derivedSources.filter((source) => source.isSelected).map((source) => [source.id, source.sqlText]).sort()]);
        state.relationshipCandidates = [];
        state.errorState.relationships = undefined;
      })
      .addCase(fetchRelationships.fulfilled, (state, action) => {
        if (state.relationshipRequestId !== action.meta.requestId) return;
        state.relationshipRequestId = null;
        const scopeKey = JSON.stringify([state.activeSttmId ?? null, state.activeProjectId ?? null,
          resolveSelectedSourceTables(state).map((table) => table.qualifiedName).sort(),
          state.derivedSources.filter((source) => source.isSelected).map((source) => [source.id, source.sqlText]).sort()]);
        if (state.relationshipScopeKey && state.relationshipScopeKey !== scopeKey) {
          state.loadState.relationships = "idle";
          state.relationshipCandidates = [];
          return;
        }
        state.loadState.relationships = "success";
        const selectedTableIds = new Set(
          [
            ...resolveSelectedSourceTables(state).map((table) => table.qualifiedName),
            ...state.derivedSources
              .filter((source) => source.isSelected)
              .flatMap((source) => [source.id, `DERIVED.${source.sourceName}`]),
          ].map((relationId) => relationId.toUpperCase()),
        );
        // Saved mappings keep their authored graph; discovery only populates
        // suggestions, including high-confidence joins, until explicit acceptance.
        if (state.activeSttmId) {
          const activeSignatures = new Set(state.relationships.map(normalizedRelationshipSignature));
          state.relationshipCandidates = deduplicateRelationships(action.payload.filter(
            (item) =>
              Boolean(item.leftTableId) &&
              Boolean(item.rightTableId) &&
              selectedTableIds.has(String(item.leftTableId).toUpperCase()) &&
              selectedTableIds.has(String(item.rightTableId).toUpperCase()) &&
              !activeSignatures.has(normalizedRelationshipSignature(item)),
          ).map((item) => ({ ...item, reviewRequired: true, locked: false })));
          return;
        }
        // Relationship discovery can return an explicitly high-confidence
        // recommendation with review_required=true. High confidence is safe to
        // materialize on the relationship canvas immediately; medium and low
        // confidence candidates must continue through the review UI. Learned
        // joins are always offered in Add Join so the user decides reuse.
        const isAutoJoin = (item: JoinConfig) =>
          item.evidence?.projection_kind !== "single_table_passthrough" &&
          item.source !== "LEARNED" &&
          (!item.reviewRequired || (item.confidence ?? 0) >= 0.8);
        const activePayload = action.payload
          .filter(isAutoJoin)
          .map((item) => ({
            ...item,
            reviewRequired: false,
            locked: true,
          }));
        const reviewPayload = action.payload.filter((item) => !isAutoJoin(item));
        const merged = deduplicateRelationships([...state.relationships, ...activePayload].filter(
          (item) =>
            Boolean(item.leftTableId) &&
            Boolean(item.rightTableId) &&
            selectedTableIds.has(String(item.leftTableId).toUpperCase()) &&
            selectedTableIds.has(String(item.rightTableId).toUpperCase()),
        ));
        state.relationships = merged;
        const activeSignatures = new Set(merged.map(normalizedRelationshipSignature));
        state.relationshipCandidates = deduplicateRelationships(reviewPayload.filter(
          (item) =>
            Boolean(item.leftTableId) &&
            Boolean(item.rightTableId) &&
            selectedTableIds.has(String(item.leftTableId).toUpperCase()) &&
            selectedTableIds.has(String(item.rightTableId).toUpperCase()) &&
            !activeSignatures.has(normalizedRelationshipSignature(item)),
        ));
      })
      .addCase(fetchRelationships.rejected, (state, action) => {
        if (state.relationshipRequestId !== action.meta.requestId) return;
        state.relationshipRequestId = null;
        const scopeKey = JSON.stringify([state.activeSttmId ?? null, state.activeProjectId ?? null,
          resolveSelectedSourceTables(state).map((table) => table.qualifiedName).sort(),
          state.derivedSources.filter((source) => source.isSelected).map((source) => [source.id, source.sqlText]).sort()]);
        if (state.relationshipScopeKey && state.relationshipScopeKey !== scopeKey) {
          state.loadState.relationships = "idle";
          return;
        }
        state.loadState.relationships = "error";
        state.errorState.relationships = action.payload as string;
      });

    // ── runAutoMap ──
    builder
      .addCase(autoMapBatchesInitialized, (state, action) => {
        if(action.payload.requestId && !isCurrentAutoMapRun(state,action.payload.requestId))return;
        state.autoMapProcessingIds = [];
        state.autoMapStatusMessage = `Preparing batches · 0/${state.autoMapRun?.targetNames?.length??action.payload.totalCount} targets processed`;
      })
      .addCase(autoMapBatchStarted, (state, action) => {
        if (action.payload.requestId && !isCurrentAutoMapRun(state, action.payload.requestId)) return;
        if (state.autoMapRun && action.payload.targetBindings) state.autoMapRun.targetBindings = action.payload.targetBindings;
        if (state.autoMapRun && action.payload.targetNames) {
          if(!state.autoMapRun.targetNames?.length)state.autoMapRun.targetNames = action.payload.targetNames;
          for (const mapping of state.mappings) if (!action.payload.targetNames.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn))) restoreAutoMapStatus(state, mapping);
        }
        if (action.payload.requestId && !isCurrentAutoMapRun(state, action.payload.requestId)) return;
        state.autoMapProcessingIds = action.payload.processingIds;
        for (const mapping of state.mappings) {
          if (action.payload.processingIds.includes(mapping.id) && mapping.status !== "MAPPED"
            && !autoMapRowIsEdited(state, mapping)) {
            mapping.status = "PROCESSING";
          }
        }
        state.autoMapStatusMessage = `Model running · ${state.autoMapRun?.processedTargetNames?.length??0}/${state.autoMapRun?.targetNames?.length??action.payload.totalCount} targets processed`;
      })
      .addCase(autoMapBatchApplied, (state, action) => {
        if (action.payload.requestId && !isCurrentAutoMapRun(state, action.payload.requestId)) return;
        if (!autoMapInputsMatch(state)) return;
        state.autoMapProcessingIds = state.autoMapProcessingIds.filter(
          (id) => !action.payload.completedMappingIds.includes(id),
        );
        if (state.autoMapRun) state.autoMapRun.valuesRevision = action.payload.valuesRevision;
        if (action.payload.validationValuesSignature) {
          state.validationValuesSignature = action.payload.validationValuesSignature;
          if (state.autoMapRun) state.autoMapRun.sharedInputs = autoMapSharedInputs(state);
        }
        applyAutoMapResponseToState(state, action.payload.response);
        // Enable grouping as soon as auto-map results land, even if the thunk
        // later rejects during post-processing.
        state.autoMapGroupingEnabled = true;
        const run=state.autoMapRun;
        if(run){
          const done=new Set(run.processedTargetNames??[]);
          for(const id of action.payload.completedMappingIds){
            const row=state.mappings.find(item=>item.id===id);
            const target=run.targetNames?.find(name=>normalizeTargetKey(name)===normalizeTargetKey(row?.targetColumn??''));
            if(target)done.add(target);
          }
          run.processedTargetNames=[...done];
          state.autoMapStatusMessage=`Processing mappings · ${done.size}/${run.targetNames?.length??0} targets processed`;
        }
      })
      .addCase(autoMapBatchFailed, (state, action) => {
        if(action.payload.requestId && !isCurrentAutoMapRun(state,action.payload.requestId))return;
        state.autoMapProcessingIds = state.autoMapProcessingIds.filter(
          (id) => !action.payload.completedMappingIds.includes(id),
        );
        for (const mapping of state.mappings) {
          if (action.payload.completedMappingIds.includes(mapping.id) && mapping.status === "PROCESSING") {
            restoreAutoMapStatus(state, mapping);
          }
        }
        state.errorState.autoMap = action.payload.errorMessage;
        state.autoMapStatusMessage = `Some targets could not complete · ${state.autoMapRun?.processedTargetNames?.length??0}/${state.autoMapRun?.targetNames?.length??action.payload.totalCount} targets processed. Completed proposals are retained.`;
      })
      .addCase(acceptPendingAiMappingReviews.pending, (state, action) => {
        state.aiMappingReviewApplying = action.meta.arg?.all ? "all" : "one";
      })
      .addCase(acceptPendingAiMappingReviews.fulfilled, (state) => {
        state.aiMappingReviewApplying = null;
      })
      .addCase(acceptPendingAiMappingReviews.rejected, (state, action) => {
        state.aiMappingReviewApplying = null;
        state.errorState.autoMap = typeof action.payload === "string" ? action.payload : "Could not verify project Values; proposals were retained.";
      })
      .addCase(runAutoMap.pending, (state, action) => {
        let scope: {names: string[]; existing: string[]};
        try { scope = autoMapScope(state, action.meta.arg); }
        catch { scope = {names: [], existing: []}; }
        state.autoMapRun = {
          requestId: action.meta.requestId,
          sttmId: state.activeSttmId,
          projectId: state.activeProjectId,
          baseline: Object.fromEntries(state.mappings.map((mapping) => [mapping.id, cloneMappingSnapshot(mapping)])),
          expectedInputs: Object.fromEntries(state.mappings.map((mapping) => [mapping.id, autoMapInputSignature(mapping)])),
          targetNames: scope.names,
          reevaluateTargets: scope.existing,
          sharedInputs: autoMapSharedInputs(state),
        };
        for (const mapping of state.mappings) {
          if (state.autoMapRun.targetNames?.some(name => normalizeTargetKey(name) === normalizeTargetKey(mapping.targetColumn)) && !autoMapRowIsEdited(state, mapping)) mapping.status = "PROCESSING";
        }
        state.mappingLoading = true;
        state.autoMapStatusMessage = "Preparing mapping-ready semantic context.";
        state.autoMapProcessingIds = [];
        state.autoMapGroupingEnabled = false;
        state.errorState.autoMap = undefined;
      })
      .addCase(runAutoMap.fulfilled, (state, action) => {
        if (!isCurrentAutoMapRun(state, action.meta.requestId)) return;
        state.mappingLoading = false;
        state.autoMapProcessingIds = [];
        for (const mapping of state.mappings) {
          restoreAutoMapStatus(state, mapping);
        }
        const completedCounts = action.payload ? action.payload.completion ?? autoMapCompletionCounts(state,
          state.autoMapRun?.targetNames ?? [], action.meta.requestId, 0) : null;
        const nativeDelivery = state.autoMapRun?.deliveryTrace;
        const reviewedTargetNames = state.autoMapRun?.targetNames ?? [];
        const reviewedBaseline = state.autoMapRun?.baseline ?? {};
        state.autoMapRun = null;
        // Keep grouping on whenever auto-map produced confidence scores, even if
        // the thunk returned an empty payload after streaming batch updates.
        state.autoMapGroupingEnabled =
          Boolean(action.payload)
          || state.mappings.some((mapping) => typeof mapping.confidenceScore === "number");
        if (!action.payload) return;
        state.autoMapOutcome = action.payload.autoMapOutcome ? {...action.payload.autoMapOutcome, native_ui_delivery: nativeDelivery ?? []} : null;
        state.autoMapStatusMessage =
          action.payload.autoMappingReview?.headline ??
          (action.payload.failedTargets.length > 0
            ? `Auto-map finished with ${action.payload.failedTargets.length} issue(s).`
            : null);
        for (const row of state.mappings) row.status = rowMappingStatus(row, selectionValidationSignature(state));
        const sheetRows = state.mappings.filter(row => reviewedTargetNames.some(name => normalizeTargetKey(name) === normalizeTargetKey(row.targetColumn)));
        const sheetReview = action.payload.sheetReviewV1 || sheetRows.some(row => row.aiCandidates?.length);
        if (sheetReview) {
          if (completedCounts) state.autoMapStatusMessage = autoMapCompletionMessage(reviewedTargetNames.length, completedCounts)
            + autoMapBudgetSkipNotice(autoMapBudgetSkippedCount(action.payload.autoMappingReview));
          state.chatMessages.push({id: createChatMessageId(), role: "assistant", createdAt: new Date().toISOString(),
            content: mappingReviewSummary(sheetRows, reviewedBaseline, resolveSelectedSourceTables(state), state.derivedSources, state.activeSttmId, action.meta.requestId),
            status: "completed"});
          state.assistantUnreadCount += 1;
        } else if (action.payload.reviewSummary) {
          state.chatMessages.push({
            id: createChatMessageId(),
            role: "assistant",
            content: action.payload.reviewSummary,
            createdAt: new Date().toISOString(),
            status: (action.payload.autoMappingReview?.action_required_count
              ?? action.payload.autoMappingReview?.unresolved_count ?? 0) > 0
              || action.payload.failedTargets.length > 0 ? "needs_input" : "completed",
          });
          state.assistantUnreadCount += 1;
        }
        if (action.payload.semanticBundleId) {
          state.semanticBundleId = action.payload.semanticBundleId;
        }
        if (action.payload.semanticViewName) {
          state.semanticViewName = action.payload.semanticViewName;
        }
        if (action.payload.semanticContextItems) {
          state.semanticContextItems = action.payload.semanticContextItems;
        }
      })
      .addCase(runAutoMap.rejected, (state, action) => {
        if (!isCurrentAutoMapRun(state, action.meta.requestId)) return;
        state.mappingLoading = false;
        state.autoMapProcessingIds = [];
        for (const mapping of state.mappings) {
          restoreAutoMapStatus(state, mapping);
        }
        state.autoMapRun = null;
        state.autoMapStatusMessage = null;
        // Partial batch success may already have confidence scores applied.
        state.autoMapGroupingEnabled = state.mappings.some(
          (mapping) => typeof mapping.confidenceScore === "number",
        );
        state.errorState.autoMap =
          (action.payload as string | undefined) ?? "Auto-map failed.";
      });

    // ── sendChatMessage ──
    builder
      .addCase(sendChatMessage.pending, (state, action) => {
        state.chatLoading = true;
        // Do NOT clear pendingAiMappingReviews here: a still-unactioned review
        // from a prior turn (e.g. a transformation-rule proposal) must survive
        // follow-up chat turns, matching pendingDerivedSourceDraft, which is
        // already left untouched on send. A fresh batch of reviews replaces
        // only the matching mappingId entries (see sendChatMessage.fulfilled).
        const msg = action.meta.arg.trim();
        if (msg) {
          state.chatMessages.push({ id: createChatMessageId(), role: "user", content: msg, createdAt: new Date().toISOString() });
        }
      })
      .addCase(sendChatMessage.fulfilled, (state, action) => {
        state.chatLoading = false;
        if (!action.payload) return;
        const reply = state.chatMessages.find(item => item.id === action.payload.messageId);
        if (reply) reply.createdAt = new Date().toISOString();
        const restoredOutcome = action.payload.response.meta?.auto_map_outcome;
        if (restoredOutcome && typeof restoredOutcome === "object") {
          state.autoMapOutcome = restoredOutcome as Record<string, unknown>;
        }
        if (action.payload.semanticRefresh) {
          applySemanticRefreshToState(state, action.payload.semanticRefresh);
        }
        if (isConversationEnvelopeResponse(action.payload.response)) {
          const conversationResponse = action.payload.response;
          state.agentThreadId =
            (typeof conversationResponse.context?.thread_id === "string"
              ? conversationResponse.context.thread_id
              : state.agentThreadId);
          state.agentLogicalConversationId =
            (typeof conversationResponse.context?.logical_conversation_id === "string"
              ? conversationResponse.context.logical_conversation_id
              : typeof conversationResponse.meta?.logical_conversation_id === "string"
                ? conversationResponse.meta.logical_conversation_id
                : conversationResponse.data?.artifact?.conversation_id ??
                  state.agentLogicalConversationId);
          state.agentPhysicalThreadSegment =
            (typeof conversationResponse.context?.physical_thread_segment === "number"
              ? conversationResponse.context.physical_thread_segment
              : typeof conversationResponse.meta?.thread_segment === "number"
                ? conversationResponse.meta.thread_segment
                : state.agentPhysicalThreadSegment);
          state.agentParentMessageId = null;
          if (action.payload.messageId) {
            const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
            if (message) {
              message.content = (conversationResponse.data?.message ?? "").trim();
              message.status =
                (conversationResponse.data?.status as "completed" | "needs_input" | "failed" | undefined) ??
                "completed";
              message.options =
                conversationResponse.data?.artifact?.quick_replies?.map((item) => String(item)).filter(Boolean) ??
                [];
              message.isStreaming = false;
              message.requestId = conversationResponse.request_id ?? null;
              message.conversationId = conversationResponse.data?.artifact?.conversation_id ?? null;
              message.feedbackStatus = "idle";
              message.feedbackRating = null;
            }
          }
          return;
        }

        state.agentThreadId =
          action.payload.response.thread_id ??
          (typeof action.payload.response.context?.thread_id === "string"
            ? action.payload.response.context.thread_id
            : state.agentThreadId);
        state.agentLogicalConversationId =
          (typeof action.payload.response.context?.logical_conversation_id === "string"
            ? action.payload.response.context.logical_conversation_id
            : typeof action.payload.response.meta?.logical_conversation_id === "string"
              ? action.payload.response.meta.logical_conversation_id
              : state.agentLogicalConversationId);
        state.agentPhysicalThreadSegment =
          (typeof action.payload.response.context?.physical_thread_segment === "number"
            ? action.payload.response.context.physical_thread_segment
            : typeof action.payload.response.meta?.thread_segment === "number"
              ? action.payload.response.meta.thread_segment
              : state.agentPhysicalThreadSegment);
        state.agentParentMessageId =
          action.payload.response.parent_message_id ??
          action.payload.response.context?.parent_message_id ??
          null;
        state.semanticBundleId =
          action.payload.response.data?.semantic_refresh_status?.bundle_id ?? state.semanticBundleId;
        state.semanticBundleLabel =
          (action.payload.response.data?.semantic_refresh_status?.bundle_label as string | undefined) ??
          (typeof action.payload.response.data?.artifact?.summary === "object" &&
          action.payload.response.data?.artifact?.summary &&
          "bundle_label" in action.payload.response.data.artifact.summary
            ? (action.payload.response.data.artifact.summary.bundle_label as string | null)
            : state.semanticBundleLabel);
        state.semanticLevel =
          action.payload.response.data?.semantic_level_achieved ?? state.semanticLevel;
        state.semanticStatus =
          action.payload.response.data?.semantic_refresh_status?.status ?? state.semanticStatus;
        state.semanticViewName = extractSemanticViewNameFromStatus(
          action.payload.response.data?.semantic_refresh_status as Record<string, unknown> | undefined,
          state.semanticViewName,
        );
        state.semanticContextItems =
          normalizeSemanticContextItems(
            action.payload.response.context?.semantic_context as Array<Record<string, unknown>> | undefined,
          ) ?? state.semanticContextItems;
        state.semanticLineage = Array.isArray(action.payload.response.context?.derived_source_lineage)
          ? action.payload.response.context.derived_source_lineage
          : state.semanticLineage;
        state.semanticDatahubContext =
          (action.payload.response.context?.datahub_context as Record<string, unknown> | null | undefined) ??
          state.semanticDatahubContext;
        const resolved = resolveAgentResponseParts(action.payload.response);
        if (resolved.artifactType === "semantic_context") {
          state.semanticContextSummary =
            (resolved.artifact as Record<string, unknown> | null) ??
            state.semanticContextSummary;
        }
        if (
          resolved.artifactType === "derived_source_draft"
          && resolved.artifact
          && resolved.artifact.open_in_builder !== false
        ) {
          const artifact = resolved.artifact;
          if (typeof artifact.sql_text === "string") {
          const artifactSelectedColumns =
            typeof artifact.selected_columns_by_table === "object" &&
            artifact.selected_columns_by_table !== null
              ? (artifact.selected_columns_by_table as Record<string, string[]>)
              : null;
          state.pendingDerivedSourceDraft = {
            sqlText: artifact.sql_text as string,
            sourceNameSuggestion:
              (artifact.source_name_suggestion as string | null) ?? null,
            semanticViewName:
              (artifact.semantic_view_name as string | null) ??
              state.semanticViewName,
            semanticBundleLabel: state.semanticBundleLabel,
            previewRows:
              (artifact.preview_rows as Array<Record<string, unknown>> | undefined) ??
              [],
            selectedColumnsByTable: artifactSelectedColumns,
            selectedTableIds: action.payload.selectedTableIds,
            drivingTableId: action.payload.drivingTableId,
            requestSummary:
              (artifact.request_summary as string | null) ??
              action.payload.userMessage,
            purpose: (artifact.purpose as string | null) ?? action.payload.userMessage,
            businessDescription:
              (artifact.business_description as string | null) ??
              (artifact.request_summary as string | null) ??
              action.payload.userMessage,
            grain: (artifact.grain as string | null) ?? null,
            keys: Array.isArray(artifact.keys) ? (artifact.keys as string[]) : [],
            outputColumns: Array.isArray(artifact.output_columns)
              ? (artifact.output_columns as Array<Record<string, unknown>>)
              : [],
            columnSemantics: Array.isArray(artifact.column_semantics)
              ? (artifact.column_semantics as Array<Record<string, unknown>>)
              : [],
            generatedByRequestId:
              (action.payload.response.request_id as string | null | undefined) ?? null,
            existingDerivedSource: (() => {
              const existing = artifact.existing_derived_source as
                | { derived_source_id?: string; name?: string; version?: number }
                | undefined;
              return existing?.derived_source_id
                ? {
                    id: existing.derived_source_id,
                    name: existing.name ?? existing.derived_source_id,
                    version: existing.version ?? null,
                  }
                : null;
            })(),
          };
          state.derivedSourceDraftRequested = false;
          }
        }
        const clarificationOptions = extractClarificationOptions(action.payload.response);
        const responseStatus = action.payload.response.data?.status as
          | "completed"
          | "needs_input"
          | "failed"
          | undefined;
        const pendingReviews = buildPendingAiMappingReviews(
          state.mappings,
          action.payload.selectedMappingIds ?? [],
          state.activeMappingId,
          action.payload.response,
        );
        if (action.payload.messageId) {
          let finalMessage = extractAssistantDisplayText(
            action.payload.response,
            pendingReviews,
          );
          const delegation = action.payload.response.meta?.delegation;
          if (
            delegation
            && typeof delegation === "object"
            && (delegation as Record<string, unknown>).status === "unavailable"
          ) {
            const detail = String(
              (delegation as Record<string, unknown>).detail
              ?? "The requested semantic analysis is unavailable for the current source selection.",
            );
            finalMessage = `${finalMessage}\n\n⚠️ ${detail} Refresh semantic context or adjust the selected source tables, then retry.`.trim();
          }
          if (
            resolved.artifactType === "derived_source_draft"
            && resolved.artifact?.open_in_builder === false
          ) {
            const scopeDetail = String(
              resolved.artifact.scope_detail
              ?? "The generated SQL references tables outside the current source selection.",
            );
            finalMessage = `${finalMessage}\n\n⚠️ ${scopeDetail}`.trim();
          }
          const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
          if (message) {
            message.content = finalMessage;
            message.status = responseStatus ?? "completed";
            message.options = clarificationOptions;
            message.isStreaming = false;
          }
        }
        const datahubContext = action.payload.response.context?.datahub_context as
          | Record<string, unknown>
          | null
          | undefined;
        state.datahubStatus =
          typeof datahubContext?.status === "string" ? datahubContext.status : state.datahubStatus;
        if (pendingReviews.length > 0) {
          // Merge rather than replace: a fresh batch only supersedes reviews
          // for the mappingIds it actually covers, so an older still-pending
          // review for a different column (not touched by this turn) stays
          // in the queue instead of being discarded - matching how
          // pendingDerivedSourceDraft already survives unrelated turns.
          const freshIds = new Set(pendingReviews.map((review) => review.mappingId));
          const carryOver = state.pendingAiMappingReviews.filter(
            (review) => !freshIds.has(review.mappingId),
          );
          state.pendingAiMappingReviews = [...pendingReviews, ...carryOver];
        }
      })
      .addCase(sendChatMessage.rejected, (state, action) => {
        state.chatLoading = false;
        const payload = action.payload as
          | {
              errorMessage?: string;
              semanticRefresh?: SemanticRefreshResult | null;
            }
          | undefined;
        if (payload?.semanticRefresh) {
          applySemanticRefreshToState(state, payload.semanticRefresh);
        }
      })
      .addCase(submitChatFeedback.fulfilled, (state, action) => {
        const message = state.chatMessages.find((item) => item.id === action.payload.messageId);
        if (!message) return;
        message.feedbackStatus = "sent";
        message.feedbackRating = action.payload.rating ?? null;
      })
      .addCase(submitChatFeedback.rejected, (state, action) => {
        const payload = action.payload as { messageId?: string } | undefined;
        if (!payload?.messageId) return;
        const message = state.chatMessages.find((item) => item.id === payload.messageId);
        if (!message) return;
        message.feedbackStatus = "failed";
      })
      .addCase(fetchAssistantSignals.fulfilled, (state, action) => {
        applyAssistantSignalsData(state, action.payload);
      })
      .addCase(updateAssistantPreferences.fulfilled, (state, action) => {
        state.assistantPreferences = action.payload.settings;
      })
      .addCase(evaluateFirRecommendations.pending, (state) => {
        state.firRecommendationLoading = true;
        // FIR 2.0 is the only proactive guidance source. Clear any saved
        // conversation-signal cards so legacy generic prompts cannot reappear.
        state.assistantSignals = [];
        state.assistantUnreadCount = 0;
      })
      .addCase(evaluateFirRecommendations.fulfilled, (state, action) => {
        const payload = action.payload as Record<string, unknown>;
        if (payload._cancelled) return;
        const correlationId = payload._correlationId as string | undefined;
        if (
          correlationId &&
          correlationId !== `fir_eval_${_firRecommendationCorrelationCounter}`
        ) {
          return;
        }
        const incoming = (payload.items as FIRRecommendation[] | undefined) ?? [];
        const currentCheckpoint = String(payload.checkpoint ?? "") || null;
        const currentContextKey = String(payload.context_key ?? "") || null;
        const seen = new Set<string>();
        // Each evaluation response replaces the previous scope immediately.
        // The backend returns all applicable cards for the active checkpoint.
        state.firRecommendations = incoming
          .filter((item) => {
            const key = `${item.recommendation_id}:${item.content_version ?? 1}:${item.checkpoint ?? ""}:${item.scope_key ?? ""}`;
            if (seen.has(key)) return false;
            seen.add(key);
            return true;
          })
          .slice(0, 50);
        state.firPrimaryQuestion =
          (payload.primary_question as FIRRecommendation | null | undefined) ?? null;
        state.firRecommendationCheckpoint = currentCheckpoint;
        state.firRecommendationContextKey = currentContextKey;
        state.firRecommendationLoading = false;
      })
      .addCase(evaluateFirRecommendations.rejected, (state) => {
        state.firRecommendationLoading = false;
      })
      .addCase(respondToAssistantSignal.pending, (state, action) => {
        const signalId = action.meta.arg.signalId;
        const nextStatus = action.meta.arg.status ?? "responded";
        const signal = state.assistantSignals.find((item) => item.signal_id === signalId);
        if (signal) {
          signal.status = nextStatus as AssistantSignalStatus;
        }
        state.assistantUnreadCount = state.assistantSignals.filter((item) => item.status === "new").length;
      })
      .addCase(respondToAssistantSignal.fulfilled, (state, action) => {
        const signal = state.assistantSignals.find((item) => item.signal_id === action.payload.signalId);
        if (signal) {
          signal.status = action.payload.status as AssistantSignalStatus;
        }
        state.assistantUnreadCount = state.assistantSignals.filter((item) => item.status === "new").length;
      })

      // ─── openSttmFromBackend ──────────────────────────────────────
      .addCase(openSttmFromBackend.pending, (state, action) => {
        state.autoMapRun = null;
        // Mapping state is an atomic STTM-scoped document. Clear it before the
        // request starts so a slow response can never render on top of the
        // previously opened STTM. Catalog branches remain warm and reusable.
        state.sources = [];
        state.targets = [];
        state.autoMapOutcome = null;
        state.mappingSuggestions = [];
        state.chatMessages = [currentAssistantWelcome()];
        state.agentThreadId = null;
        state.agentLogicalConversationId = null;
        state.agentPhysicalThreadSegment = null;
        state.agentParentMessageId = null;
        state.sourceAttributeGroups = [];
        state.targetAttributeGroup = null;
        state.mappings = [];
        state.unassignedSqlExpressions = [];
        state.relationships = [];
        state.drivingTableId = null;
        state.sourceFilterSql = "";
        state.sourceFilterGroups = [];
        state.sourceQueryModifiers = {};
        state.sourceQuerySql = "";
        state.sourceGroupBySql = "";
        state.sourceOrderBySql = "";
        state.mappingSql = "";
        state.authoredSqlSemanticKey = null;
        state.unresolvedSourceTables = [];
        state.mappingPreviewSql = "";
        state.mappingSqlVariant = null;
        state.compiledMappingSql = "";
        state.compiledMappingPreviewSql = "";
        state.compiledMappingContextHash = null;
        state.compiledMappingScriptSql = "";
        state.compiledMappingReady = false;
        state.sqlValidatedSignature = null;
        state.sourceValidation = null;
        state.validationValuesSignature = null;
        state.activeSnapshotId = null;
        state.semanticBundleId = null;
        state.semanticBundleHash = null;
        state.semanticBundleLabel = null;
        state.semanticLevel = null;
        state.semanticStatus = null;
        state.semanticViewName = null;
        state.semanticContextSummary = null;
        state.semanticContextItems = null;
        state.semanticLineage = [];
        state.pendingDerivedSourceDraft = null;
        state.derivedSources = state.derivedSources.map((source) => ({
          ...source,
          isSelected: false,
        }));
        for (const database of state.sourceDatabases) {
          database.isSelected = false;
          for (const schema of database.schemas) {
            schema.isSelected = false;
            for (const table of schema.tables) table.isSelected = false;
          }
        }
        for (const database of state.targetDatabases) {
          database.isSelected = false;
          for (const schema of database.schemas) {
            schema.isSelected = false;
            for (const table of schema.tables) table.isSelected = false;
          }
        }
        state.attributePendingRequests = {};
        state.attributeErrors = {};
        state.attributeRequestIds = { source: null, target: null };
        state.relationshipRequestId = null;
        state.workspaceContextId = null;
        state.workspaceContextHash = null;
        state.workspaceContextSnapshotHash = null;
        state.workspaceContextPendingSnapshotHash = null;
        state.workspaceContextStatus = "idle";
        state.activeProjectId = action.meta.arg.projectId ?? null;
        state.activeSttmId = action.meta.arg.sttmId;
        state.openSttmStatus = 'loading';
        state.openSttmTargetPage = null;
        state.openSttmErrorMessage = null;
        state.openSttmRequestId = action.meta.requestId;
        state.firRecommendations = [];
        state.firPrimaryQuestion = null;
      })
      .addCase(openSttmFromBackend.fulfilled, (state, action) => {
        if (state.openSttmRequestId !== action.meta.requestId) return;
        const { sttmId, projectId, detail } = action.payload;
        const snapshot = detail.latest_snapshot as Record<string, unknown> | null | undefined;

        // Reconstruct source TableNodes from snapshot source_tables
        const snapshotSources = Array.isArray(snapshot?.source_tables)
          ? (snapshot.source_tables as Array<Record<string, string>>)
            .filter((ref) => ref && ref.database && ref.schema && ref.table)
          : [];
        const persistedSources = (detail.sources as Array<Record<string, unknown>>)
          .filter((row) => String(row.DESCRIPTION ?? row.description ?? '').startsWith('DERIVED_SOURCE:') === false)
          .map((row) => ({
            database: String(row.DATABASE_NAME ?? row.database_name ?? ''),
            schema: String(row.SCHEMA_NAME ?? row.schema_name ?? ''),
            table: String(row.TABLE_NAME ?? row.table_name ?? ''),
          }))
          .filter((ref) => ref.database && ref.schema && ref.table);
        const rawSourceCandidates = snapshotSources.length
          ? snapshotSources
          : persistedSources;
        // Older uploads persisted CTEs without their physical inputs. Their
        // derived-source inputs are still a faithful source list.
        const derivedInputSources = (
          Array.isArray(snapshot?.derived_sources) ? snapshot.derived_sources : []
        )
          .flatMap((item) => {
            const record = item as Record<string, unknown> | null;
            const base = Array.isArray(record?.base_source_tables) ? record.base_source_tables : [];
            const tableIds = Array.isArray(record?.table_ids) ? record.table_ids : [];
            return [
              ...base.map((table) => snapshotTableFqn(table)),
              ...tableIds.map((value) => String(value ?? "")),
            ];
          })
          .map((value) => qualifiedTableRefOrNull(value))
          .filter((ref): ref is TableRef => Boolean(ref))
          .map((ref) => ({ database: ref.database, schema: ref.schema, table: ref.table }));
        const rawSources = (rawSourceCandidates.length ? rawSourceCandidates : derivedInputSources)
          .filter((ref, index, all) => all.findIndex((other) =>
            sqlIdentifierKey(`${other.database}.${other.schema}.${other.table}`)
              === sqlIdentifierKey(`${ref.database}.${ref.schema}.${ref.table}`)) === index);
        state.unresolvedSourceTables = Array.isArray(snapshot?.unresolved_source_tables)
          ? (snapshot.unresolved_source_tables as unknown[]).map(String).filter(Boolean)
          : [];
        state.sources = rawSources.map((ref) => {
          const qn = `${ref.database}.${ref.schema}.${ref.table}`;
          return {
            tableId: qn,
            tableName: ref.table,
            qualifiedName: qn,
            isSelected: true,
            tag: '',
            rows: '',
            columns: 0,
          } as TableNode;
        });

        // Reconstruct target TableNode from sttm record
        const snapshotTarget = snapshotTableFqn(
          snapshot?.target_table
          ?? (Array.isArray(snapshot?.target_tables) ? snapshot.target_tables[0] : null),
        );
        const targetQn = detail.sttm.target_table ?? snapshotTarget ?? '';
        const targetParts = targetQn.split('.');
        if (targetQn) {
          state.targets = [
            {
              tableId: targetQn,
              tableName: targetParts[targetParts.length - 1] ?? targetQn,
              qualifiedName: targetQn,
              isSelected: true,
              tag: '',
              rows: '',
              columns: 0,
            } as TableNode,
          ];
        }

        // Reconstruct MappingState[] from persisted STTM attributes.
        // The backend normalizes existing TBL_STTM_ATTRIBUTES rows to lower-case
        // keys, while these fallbacks keep older saved payloads readable.
        const snapshotMappingRows = Array.isArray(snapshot?.mapping_rows)
          ? snapshot.mapping_rows as Array<Record<string, unknown>>
          : [];
        const rawMappingRows = Array.isArray(snapshot?.mapping_rows)
          ? snapshotMappingRows
          : detail.mapping_rows as Array<Record<string, unknown>>;
        const snapshotDerivedSources = (
          Array.isArray(snapshot?.derived_sources) ? snapshot.derived_sources : []
        ).filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'));
        const snapshotRelationGraph = snapshot?.relation_graph as Record<string, unknown> | null | undefined;
        const snapshotRelationNodes = Array.isArray(snapshotRelationGraph?.nodes)
          ? (snapshotRelationGraph.nodes as Array<Record<string, unknown>>)
          : [];
        const importedNodes = snapshotRelationNodes.filter(node => node.kind === 'PHYSICAL_TABLE'
          && String(node.relation_id ?? '').startsWith('sql-instance:'));
        state.sources = restoreImportedPhysicalInstances(state.sources, snapshotRelationNodes);
        const legacyAliasRewrites = buildLegacyAliasRewrites(
          snapshotRelationNodes.map((node) => {
            const nodeTable = node.table as Record<string, unknown> | null | undefined;
            if (nodeTable) {
              return {
                alias: node.alias,
                identity: String(node.relation_id ?? `${nodeTable.database}.${nodeTable.schema}.${nodeTable.table}`),
              };
            }
            const derivedId = node.derived_source_id ?? node.relation_id;
            const derivedName = snapshotDerivedSources.find(
              (item) => String(item.id ?? item.derived_source_id ?? '') === String(derivedId ?? ''),
            );
            return {
              alias: node.alias,
              identity: derivedId,
              displaySeed: derivedName?.name ?? derivedName?.source_name ?? null,
            };
          }),
        );
        const availableRelations = new Set<string>();
        const addRelation = (value: unknown): void => {
          const normalized = String(value ?? '').trim().replace(/^"|"$/g, '').toUpperCase();
          if (normalized) availableRelations.add(normalized);
        };
        for (const ref of rawSources) {
          const identity = `${ref.database}.${ref.schema}.${ref.table}`;
          addRelation(identity);
          addRelation(ref.table);
          addRelation(relationAliasFor(identity));
        }
        for (const node of importedNodes) addRelation(node.alias);
        snapshotDerivedSources.forEach((item, index) => {
          const id = String(item.id ?? item.derived_source_id ?? `derived-${index}`);
          const name = String(item.name ?? item.source_name ?? id);
          addRelation(id);
          addRelation(name);
          addRelation(`DERIVED.${name}`);
          addRelation(item.alias);
          addRelation(relationAliasFor(id, name));
        });
        for (const node of snapshotRelationNodes) {
          addRelation(node.alias);
          addRelation(node.relation_id);
          addRelation(node.derived_source_id);
          addRelation(node.physical_view_name);
          const nodeTable = node.table as Record<string, unknown> | null | undefined;
          if (nodeTable) {
            addRelation(`${nodeTable.database}.${nodeTable.schema}.${nodeTable.table}`);
            addRelation(nodeTable.table);
          }
        }
        for (const currentAlias of legacyAliasRewrites.values()) {
          addRelation(currentAlias);
        }
        const dependencyIsAvailable = (value: string): boolean => {
          if (!availableRelations.size) return true;
          const normalized = value.trim().replace(/^"|"$/g, '').toUpperCase();
          if (!normalized) return true;
          const parts = normalized
            .split('.')
            .map((part) => part.replace(/^"|"$/g, ''))
            .filter(Boolean);
          if (parts.length < 2) return true;
          const candidates: string[] = [];
          for (let start = 0; start < parts.length - 1; start += 1) {
            candidates.push(parts.slice(start, -1).join('.'));
          }
          return candidates.some((candidate) =>
            Array.from(availableRelations).some(
              (available) =>
                available === candidate
                || available.endsWith(`.${candidate}`)
                || candidate.endsWith(`.${available}`),
            ),
          );
        };
        const libraryRuleNote = (row: Record<string, unknown>) => {
          const libraryRuleId = String(row.library_rule_id ?? row.LIBRARY_RULE_ID ?? "").trim();
          if (!libraryRuleId) return {};
          const versionRaw = row.library_rule_version ?? row.LIBRARY_RULE_VERSION;
          const version = versionRaw == null || versionRaw === "" ? null : Number(versionRaw);
          return {
            libraryRuleId,
            libraryRuleName: String(row.library_rule_name ?? row.LIBRARY_RULE_NAME ?? "").trim() || null,
            libraryRuleVersion: version != null && Number.isFinite(version) ? version : null,
          };
        };
        const downgradedTargetColumns: string[] = [];
        const unassignedSqlRows = Array.isArray(snapshot?.unassigned_sql_expressions)
          ? snapshot.unassigned_sql_expressions as Array<Record<string, unknown>> : [];
        const savedMappingRows = [...rawMappingRows, ...unassignedSqlRows];
        const hydratedMappingRows = savedMappingRows.map((row, targetOrdinal) => {
          const rawSourceColumns = row.source_columns ?? row.SOURCE_COLUMNS;
          const sourceColumns = Array.isArray(rawSourceColumns)
            ? rawSourceColumns
                .map((value) => rewriteLegacyAliasReference(String(value), legacyAliasRewrites))
                .filter(Boolean)
            : typeof rawSourceColumns === 'string' && rawSourceColumns.trim()
              ? rawSourceColumns
                  .split(',')
                  .map((value) => rewriteLegacyAliasReference(value.trim(), legacyAliasRewrites))
                  .filter(Boolean)
              : [];
          const rawDependencies = row.source_dependencies ?? row.SOURCE_DEPENDENCIES;
          const sourceDependencies = Array.isArray(rawDependencies)
            ? rawDependencies
                .map((value) => rewriteLegacyAliasReference(String(value), legacyAliasRewrites))
                .filter(Boolean)
            : typeof rawDependencies === 'string' && rawDependencies.trim()
              ? rawDependencies
                  .split(',')
                  .map((value) => rewriteLegacyAliasReference(value.trim(), legacyAliasRewrites))
                  .filter(Boolean)
              : sourceColumns;
          const ruleRaw = String(row.rule ?? row.preprocessing_rule ?? row.PREPROCESSING_RULE ?? 'Direct');
          const statusRaw = String(row.status ?? row.STATUS ?? '').toUpperCase();
          const confidenceRaw = row.confidence ?? row.CONFIDENCE;
          const parsedConfidence = confidenceRaw == null || confidenceRaw === ""
            ? null
            : Number(confidenceRaw);
          const missingSourceDependencies = sourceDependencies.filter(
            (sourceColumn) => !dependencyIsAvailable(sourceColumn),
          );
          const wasMapped = statusRaw === 'MAPPED' || statusRaw === 'ACCEPTED';
          if (wasMapped && missingSourceDependencies.length > 0) {
            downgradedTargetColumns.push(
              String(row.target_column ?? row.TARGET_COLUMN ?? row.ATTRIBUTE_NAME ?? ''),
            );
          }
          const mappingModeRaw = String(row.mapping_mode ?? row.MAPPING_MODE ?? "source").toLowerCase();
          const mappingMode =
            mappingModeRaw === "constant"
              ? "constant"
              : mappingModeRaw === "attribute"
                ? "attribute"
                : "source";
          const rowId = String(row.id ?? row.mapping_row_id ?? row.MAPPING_ROW_ID ?? row.attribute_id ?? '');
          const importedSql = wasMapped && rowId.startsWith('upload:');
          const origin = row.learning_origin && typeof row.learning_origin === 'object'
            ? row.learning_origin as Record<string, unknown> : null;
          return {
            id: rowId,
            ...savedMappingEvidence(row),
            ...(missingSourceDependencies.length && (row.validation as MappingState['validation'])?.result === 'valid'
              ? {validation: null} : {}),
            targetColumn: String(row.target_column ?? row.TARGET_COLUMN ?? row.ATTRIBUTE_NAME ?? ''),
            targetSqlName: typeof row.target_sql_name === 'string' ? row.target_sql_name : undefined,
            importedProjectionSqlName: typeof row.imported_projection_sql_name === 'string' ? row.imported_projection_sql_name : undefined,
            targetType: String(row.target_type ?? row.TARGET_DATA_TYPE ?? row.DATA_TYPE ?? ''),
            sourceColumn: sourceColumns.length ? sourceColumns.join(", ") : null,
            sourceType: (row.source_type ?? null) as string | null,
            sourceColumns,
            sourceDependencies,
            mappingMode,
            constantValue:
              (row.constant_value ?? row.CONSTANT_VALUE ?? null) as string | null,
            attributeName:
              (row.attribute_name ?? row.ATTRIBUTE_NAME_ATTR ?? null) as string | null,
            expression: rewriteLegacyAliasReference(
              String(row.expression ?? row.TRANSFORMATION_EXPR ?? row.TRANSFORMATION_LOGIC ?? ''),
              legacyAliasRewrites,
            ) || null,
            ...(Array.isArray(row.selected_firm_value_names ?? row.SELECTED_FIRM_VALUE_NAMES)
              ? {
                  selectedFirmValueNames: (
                    (row.selected_firm_value_names ?? row.SELECTED_FIRM_VALUE_NAMES) as unknown[]
                  ).map((name) => String(name).trim()).filter(Boolean),
                }
              : {}),
            rule: ruleRaw as MappingRuleType,
            status: (wasMapped ? 'MAPPED' : statusRaw === 'VALIDATION_FAILED' ? 'VALIDATION_FAILED' : statusRaw === 'NEEDS_VALIDATION' ? 'NEEDS_VALIDATION' : 'UNMAPPED') as MappingStatus,
            nlRule: (row.natural_language_rule ?? row.NATURAL_LANGUAGE_RULE ?? null) as string | null,
            ...libraryRuleNote(row),
            loadOrder: row.load_order != null ? String(row.load_order) : row.LOAD_ORDER != null ? String(row.LOAD_ORDER) : null,
            description: (row.description ?? row.DESCRIPTION ?? null) as string | null,
            targetOrdinal: Number(row.target_ordinal ?? row.TARGET_ORDINAL ?? targetOrdinal),
            confidenceScore: parsedConfidence != null && Number.isFinite(parsedConfidence)
              ? parsedConfidence
              : importedSql ? 1 : null,
            confidenceReason: (row.confidence_reason ?? row.CONFIDENCE_REASON
              ?? (importedSql ? 'Imported from authored SQL.' : null)) as string | null,
            reconciliationWarnings: missingSourceDependencies.length
              ? [`Needs source reconciliation: ${missingSourceDependencies.join(', ')}`]
              : [],
            manuallySaved: Boolean(row.manually_saved ?? row.MANUALLY_SAVED ?? false),
            learningOrigin: origin?.kind === "assistant_apply" ? {
              kind: "assistant_apply", requestId: typeof origin.requestId === 'string' ? origin.requestId : null,
              artifactType: typeof origin.artifactType === 'string' ? origin.artifactType : null,
            } : null,
            manuallyEditedAfterAutoMap: Boolean(
              row.manually_edited_after_auto_map
              ?? row.MANUALLY_EDITED_AFTER_AUTO_MAP
              ?? false,
            ),
            valueBindingIds: Array.isArray(row.value_binding_ids ?? row.VALUE_BINDING_IDS)
              ? ((row.value_binding_ids ?? row.VALUE_BINDING_IDS) as unknown[]).map(String)
              : [],
            transformationClassification: String(
              row.transformation_classification ?? row.TRANSFORMATION_CLASSIFICATION ?? "",
            ) || null,
            precedentDecision: String(row.precedent_decision ?? row.PRECEDENT_DECISION ?? "") || null,
            precedentMappingId: String(row.precedent_mapping_id ?? row.PRECEDENT_MAPPING_ID ?? "") || null,
            overrideEvidence: Array.isArray(row.override_evidence ?? row.OVERRIDE_EVIDENCE)
              ? ((row.override_evidence ?? row.OVERRIDE_EVIDENCE) as unknown[]).map(String)
              : [],
          } satisfies MappingState;
        });
        state.mappings = hydratedMappingRows.slice(0, rawMappingRows.length);
        state.unassignedSqlExpressions = hydratedMappingRows.slice(rawMappingRows.length);
        state.pendingSourceReconciliation = downgradedTargetColumns.filter(Boolean);

        // Relationships and driving table from snapshot
        state.relationships = normalizeSnapshotRelationships(snapshot?.relationships);
        const drivingRef = snapshot?.driving_table as Record<string, string> | null | undefined;
        state.drivingTableId = drivingRef
          ? `${drivingRef.database}.${drivingRef.schema}.${drivingRef.table}`
          : (state.sources.find((s) => s.isSelected)?.tableId ?? null);

        // Clear attribute groups — mapping page will auto-fetch them on mount
        state.sourceAttributeGroups = [];
        state.targetAttributeGroup = null;
        state.loadState.attributes = 'idle';

        const filters = (snapshot?.filters ?? {}) as Record<string, unknown>;
        state.sourceFilterSql = String(filters.filter_sql ?? "");
        const savedSourceQuerySql = String(filters.base_query_sql ?? "");
        const normalizedSavedQuery = savedSourceQuerySql.toUpperCase();
        const sourceQueryMatchesWorkspace = !savedSourceQuerySql.trim() || snapshotDerivedSources.length > 0 || rawSources.some((ref) => {
          const qualified = `${ref.database}.${ref.schema}.${ref.table}`.toUpperCase();
          const schemaQualified = `${ref.schema}.${ref.table}`.toUpperCase();
          return normalizedSavedQuery.includes(qualified)
            || normalizedSavedQuery.includes(schemaQualified)
            || normalizedSavedQuery.includes(String(ref.table).toUpperCase());
        });
        state.sourceQuerySql = sourceQueryMatchesWorkspace ? savedSourceQuerySql : "";
        state.sourceGroupBySql = String(filters.group_by_sql ?? "");
        state.sourceOrderBySql = String(filters.order_by_sql ?? "");
        state.sourceQueryModifiers = (filters.query_modifiers ?? {}) as Record<string, string>;
        state.sourceFilterGroups = Array.isArray(filters.groups)
          ? (filters.groups as RuleGroup[])
          : [];
        const savedMappingSql = String(snapshot?.raw_mapping_sql ?? snapshot?.mapping_sql ?? "");
        const normalizedSavedMappingSql = savedMappingSql.toUpperCase();
        const snapshotHasDerivedSources = Array.isArray(snapshot?.derived_sources)
          && snapshot.derived_sources.length > 0;
        const mappingSqlMatchesWorkspace = !savedMappingSql.trim() || snapshotHasDerivedSources || rawSources.some((ref) => {
          const qualified = `${ref.database}.${ref.schema}.${ref.table}`.toUpperCase();
          const schemaQualified = `${ref.schema}.${ref.table}`.toUpperCase();
          return normalizedSavedMappingSql.includes(qualified)
            || normalizedSavedMappingSql.includes(schemaQualified)
            || normalizedSavedMappingSql.includes(String(ref.table).toUpperCase());
        });
        state.mappingSql = mappingSqlMatchesWorkspace ? savedMappingSql : "";
        state.mappingPreviewSql = mappingSqlMatchesWorkspace
          ? String(snapshot?.mapping_preview_sql ?? "")
          : "";
        const savedVariant = String(snapshot?.mapping_sql_variant ?? "");
        state.mappingSqlVariant = mappingSqlMatchesWorkspace && state.mappingPreviewSql
          ? savedVariant === "optimized" ? "optimized" : "original"
          : null;
        state.compiledMappingSql = mappingSqlMatchesWorkspace
          ? String(snapshot?.compiled_mapping_sql ?? "")
          : "";
        state.compiledMappingScriptSql = mappingSqlMatchesWorkspace
          ? String(snapshot?.compiled_mapping_script_sql ?? "") : "";
        state.compiledMappingReady = mappingSqlMatchesWorkspace && snapshot?.compiled_mapping_ready === true;
        state.compiledMappingPreviewSql = mappingSqlMatchesWorkspace
          ? String(snapshot?.compiled_mapping_preview_sql ?? "")
          : "";
        state.compiledMappingContextHash = mappingSqlMatchesWorkspace
          ? normalizeCompilerContextHash(String(snapshot?.compiled_mapping_context_hash ?? ""))
          : null;
        state.sqlValidatedSignature = readValidatedSignature(snapshot?.validation_history);
        state.sourceValidation = readSourceValidation(snapshot?.validation_history);
        state.validationValuesSignature = typeof snapshot?.validation_values_signature === "string" ? snapshot.validation_values_signature : null;

        const mappingIntent = snapshot?.mapping_intent;
        state.mappingIntent = mappingIntent && typeof mappingIntent === "object"
          ? (mappingIntent as MappingIntent)
          : null;

        const existingDerivedById = new Map(state.derivedSources.map((source) => [source.id, source]));
        const restoredDerivedSources = hydrateDerivedColumns(snapshotDerivedSources.map((item, index) => {
          const id = String(item.id ?? item.derived_source_id ?? `derived-${index}`);
          const existing = existingDerivedById.get(id);
          // The snapshot owns the mapping's derived SQL; the in-memory catalog
          // copy may belong to another mapping or an older revision. Legacy
          // snapshots kept derived SQL only on relation_graph nodes.
          const graphNode = snapshotRelationNodes.find((node) =>
            String(node.derived_source_id ?? node.relation_id ?? '') === id);
          const snapshotSqlText = String(item.sql_text ?? item.sqlText ?? graphNode?.sql_text ?? '');
          return {
            id,
            projectId: String(item.project_id ?? item.projectId ?? existing?.projectId
              ?? (id.startsWith("sql-cte:") ? state.activeProjectId : "") ?? "") || null,
            sourceName: String(item.name ?? item.source_name ?? '') || existing?.sourceName || id,
            isSelected: item.is_selected !== false,
            sqlText: snapshotSqlText || (item.definition_source_id || graphNode?.definition_relation_id ? '' : existing?.sqlText || ''),
            definitionSourceId: String(item.definition_source_id ?? graphNode?.definition_relation_id ?? '') || undefined,
            definitionSql: String(item.definition_sql ?? graphNode?.definition_sql ?? '') || undefined,
            queryScope: (item.query_scope ?? graphNode?.query_scope ?? {}) as Record<string, unknown>,
            parentDerivedSourceIds: Array.isArray(item.parent_derived_source_ids ?? graphNode?.parent_relation_ids)
              ? ((item.parent_derived_source_ids ?? graphNode?.parent_relation_ids) as unknown[]).map(String) : [],
            semanticBundleId: existing?.semanticBundleId
              ?? (String(item.semantic_bundle_id ?? item.semanticBundleId ?? '') || null),
            semanticBundleLabel: existing?.semanticBundleLabel
              ?? (String(item.semantic_bundle_label ?? item.semanticBundleLabel ?? '') || null),
            semanticViewName: existing?.semanticViewName
              ?? (String(item.semantic_view_name ?? item.semanticViewName ?? '') || null),
            semanticLevel: existing?.semanticLevel
              ?? (String(item.semantic_level ?? item.semanticLevel ?? '') || null),
            upstreamHash: existing?.upstreamHash
              ?? (String(item.upstream_hash ?? item.upstreamHash ?? '') || null),
            sourceDependencyHash: String(item.source_dependency_hash ?? item.sourceDependencyHash ?? existing?.sourceDependencyHash ?? '') || null,
            physicalViewName: String(item.physical_view_name ?? item.physicalViewName
              ?? (item.definition_source_id || graphNode?.definition_relation_id ? '' : existing?.physicalViewName) ?? '') || null,
            generatedByRequestId: String(item.generated_by_request_id ?? item.generatedByRequestId ?? existing?.generatedByRequestId ?? '') || null,
            purpose: String(item.purpose ?? existing?.purpose ?? '') || null,
            businessDescription: String(item.business_description ?? item.businessDescription ?? existing?.businessDescription ?? '') || null,
            grain: String(item.grain ?? existing?.grain ?? '') || null,
            keys: Array.isArray(item.keys) ? item.keys.map(String) : (existing?.keys ?? []),
            outputColumns: Array.isArray(item.output_columns ?? item.outputColumns)
              ? (item.output_columns ?? item.outputColumns) as Array<Record<string, unknown>>
              : Array.isArray(graphNode?.output_columns)
                ? graphNode.output_columns as Array<Record<string, unknown>>
                : (existing?.outputColumns ?? []),
            columnSemantics: Array.isArray(item.column_semantics ?? item.columnSemantics)
              ? (item.column_semantics ?? item.columnSemantics) as Array<Record<string, unknown>>
              : (existing?.columnSemantics ?? []),
            semanticProjection:
              (item.semantic_projection ?? item.semanticProjection ?? existing?.semanticProjection ?? {}) as Record<string, unknown>,
            semanticQuality: String(item.semantic_quality ?? item.semanticQuality ?? existing?.semanticQuality ?? '') || null,
            lineageDepth: Number(item.lineage_depth ?? item.lineageDepth ?? existing?.lineageDepth ?? 0),
            alias: String(item.alias ?? existing?.alias ?? '') || undefined,
            drivingTableId: String(item.driving_table_id ?? item.drivingTableId ?? '') || undefined,
            tableIds: Array.isArray(item.table_ids ?? item.tableIds)
              ? ((item.table_ids ?? item.tableIds) as unknown[]).map(String)
              : (existing?.tableIds ?? []),
            baseSourceTables: Array.isArray(item.base_source_tables ?? item.baseSourceTables)
              ? (item.base_source_tables ?? item.baseSourceTables) as TableRef[]
              : (existing?.baseSourceTables ?? []),
            selectedColumnsByTable:
              (item.selected_columns_by_table ?? item.selectedColumnsByTable ?? existing?.selectedColumnsByTable ?? {}) as Record<string, string[]>,
            joins: Array.isArray(item.joins) ? item.joins as DerivedSource['joins'] : (existing?.joins ?? []),
            filters: Array.isArray(item.filters) ? item.filters as RuleGroup[] : (existing?.filters ?? []),
            columns: Array.isArray(item.columns) ? item.columns as Column[] : (existing?.columns ?? []),
          } satisfies DerivedSource;
        }), state.sourceAttributeGroups);
        state.derivedSources = mergeDerivedSourceLists(
          restoredDerivedSources,
          [...existingDerivedById.values()].filter(source => !source.id.startsWith("sql-cte:"))
            .map(source => ({...source, isSelected: false})),
        );
        const graphEdges = snapshotRelationGraph?.edges;
        if (Array.isArray(graphEdges)) {
          const relationLabels = new Map<string, string>();
          for (const source of state.derivedSources) {
            // RelationshipFlow uses the stable derived-source ID as its node
            // identity; DERIVED.<name> is display text only.
            relationLabels.set(source.id, source.id);
          }
          const savedRelationships = state.relationships;
          state.relationships = normalizeSnapshotRelationships(graphEdges, relationLabels).map(edge => {
            const matching = savedRelationships.filter(saved =>
              saved.leftTableId === edge.leftTableId && saved.rightTableId === edge.rightTableId && saved.joinType === edge.joinType);
            const original = savedRelationships.find(saved => saved.id === edge.id)
              ?? (matching.length === 1 ? matching[0] : undefined);
            return {
              ...edge,
              leftRelationOverride: edge.leftRelationOverride ?? original?.leftRelationOverride,
              rightRelationOverride: edge.rightRelationOverride ?? original?.rightRelationOverride,
            };
          });
        }

        // The driving relation may be a derived source, which has no TableRef.
        const savedDrivingRelationId = String(snapshot?.driving_relation_id ?? "");
        const drivingCandidates = [
          savedDrivingRelationId,
          state.drivingTableId ?? "",
        ].filter(Boolean);
        state.drivingTableId = drivingCandidates
          .map((candidate) =>
            state.sources.find((table) => table.tableId.toUpperCase() === candidate.toUpperCase())?.tableId
            ?? state.derivedSources.find((source) => source.id === candidate)?.id)
          .find(Boolean)
          ?? state.sources.find((table) => table.isSelected)?.tableId
          ?? null;
        const savedAuthoredKey = String(snapshot?.authored_sql_semantic_key ?? "") || null;
        state.authoredSqlSemanticKey = state.mappingSql.trim()
          // Keep legacy SQL recoverable, but never rebind an unverified artifact
          // to the current rows just because the snapshot has no key.
          ? savedAuthoredKey
          : null;

        // Semantic identity is snapshot-scoped. Never retain the previous
        // mapping's bundle when this mapping has no linked semantic bundle.
        const semantic = (snapshot?.semantic ?? {}) as Record<string, unknown>;
        state.semanticBundleId = String(
          detail.sttm.semantic_bundle_id ?? semantic.bundle_id ?? "",
        ) || null;
        state.semanticBundleLabel = String(semantic.bundle_label ?? "") || null;
        state.semanticLevel = String(semantic.level ?? "") || null;
        state.semanticStatus = String(semantic.status ?? "") || null;
        state.semanticViewName = String(semantic.view_name ?? "") || null;
        state.semanticContextSummary = null;
        state.semanticContextItems = savedCompilerSemanticContext(
          String(snapshot?.compiled_mapping_context_hash ?? ""),
          String(snapshot?.project_id ?? detail.sttm.project_id ?? ""),
          snapshot?.compiled_mapping_semantic_context,
          String(snapshot?.project_id ?? ""),
        );
        state.semanticLineage = [];
        state.semanticDatahubContext = null;
        state.datahubStatus = null;

        // Reset transient state
        const checkedIds = Array.isArray(snapshot?.checked_mapping_row_ids)
          ? snapshot.checked_mapping_row_ids.map(String)
          : null;
        const activeIds = new Set(state.mappings.map(row => row.id));
        state.selectedMappingIds = checkedIds?.filter(id => activeIds.has(id)) ?? [];
        state.activeMappingId = String(snapshot?.active_mapping_row_id ?? "") || null;
        state.pendingAiMappingReviews = [];
        state.mappingSuggestions = [];
        state.autoMapStatusMessage = null;
        state.autoMapOutcome = (snapshot?.auto_map_outcome as Record<string, unknown> | null) ?? null;

        // Chat and notification state belongs to user + project + mapping. A
        // newly opened STTM must never inherit the previous workspace thread.
        state.chatMessages = [currentAssistantWelcome()];
        state.agentThreadId = null;
        state.agentLogicalConversationId = null;
        state.agentPhysicalThreadSegment = null;
        state.agentParentMessageId = null;
        const savedMemory = snapshot?.assistant_memory as Record<string, unknown> | undefined;
        const sameOwner = savedMemory?.owner_id && String(savedMemory.owner_id) === String(state.session?.user_id ?? "");
        if (sameOwner && savedMemory?.project_id === projectId && savedMemory?.sttm_id === sttmId) {
          state.agentLogicalConversationId = typeof savedMemory.logical_conversation_id === "string" ? savedMemory.logical_conversation_id : null;
          const history = Array.isArray(snapshot?.conversation_history) ? snapshot.conversation_history : [];
          state.chatMessages = history.flatMap((value) => {
            const turn = value as Record<string, unknown>;
            return (turn.role === "user" || turn.role === "assistant") && typeof turn.content === "string"
              ? [{ id: createChatMessageId(), role: turn.role, content: turn.content,
                  createdAt: typeof turn.createdAt === "string" ? turn.createdAt : undefined } as ChatMessage] : [];
          });
        }
        state.assistantSignals = [];
        state.assistantInferences = [];
        state.assistantUnreadCount = 0;
        state.firRecommendations = [];
        state.firPrimaryQuestion = null;
        state.firRecommendationCheckpoint = null;
        state.firRecommendationContextKey = null;

        // Set active STTM identity
        state.activeSttmId = sttmId;
        state.activeProjectId = projectId;
        state.activeSttmName = detail.sttm.sttm_name ?? null;
        state.activeSttmDescription = detail.sttm.description ?? null;
        state.activeProjectName = detail.project?.project_name ?? null;
        state.activeSnapshotId = String(
          snapshot?.snapshot_id ?? detail.sttm.last_snapshot_id ?? "",
        ) || null;
        state.sessionSavedAt = new Date().toISOString();

        // Determine target page from snapshot page field.
        // 'summary' → summary step, 'mapping' → mapping step, anything else (incl.
        // 'builder' or absent snapshot) → source/target selection step.
        const page = typeof snapshot?.page === 'string' ? snapshot.page : '';
        const durableRouteEnabled = process.env.NEXT_PUBLIC_DURABLE_STTM_ROUTE_V1 !== "false";
        const routeBase = durableRouteEnabled
          ? `/sttm/builder/${encodeURIComponent(sttmId)}`
          : "/sttm/builder/new";
        const targetPage =
          page === 'summary' ? `${routeBase}/summary` :
          page === 'mapping' || state.mappings.length > 0
            ? `${routeBase}/mapping`
            : routeBase;

        state.compiledMappingDisplayKey = state.compiledMappingPreviewSql.trim() ? compiledSqlDisplayKey(state) : null;
        state.openSttmStatus = 'success';
        state.openSttmTargetPage = targetPage;
        state.openSttmErrorMessage = null;
        state.openSttmRequestId = null;
      })
      .addCase(openSttmFromBackend.rejected, (state, action) => {
        if (state.openSttmRequestId !== action.meta.requestId) return;
        state.openSttmStatus = 'error';
        state.openSttmErrorMessage = String(action.payload ?? 'Failed to load STTM.');
        state.openSttmTargetPage = null;
        state.openSttmRequestId = null;
      })
      .addMatcher((action) => action.type.startsWith('sttmBuilder/'), (state) => {
        for (const row of state.mappings) row.status = rowMappingStatus(row);
      });
  },
});

export const {
  recordSqlAssistantSummary,
  setSourceValidation,
  setValidationValuesSignature,
  clearAssistantSignalsForContext,
  assistantStreamStarted,
  assistantStreamDelta,
  assistantStreamSqlDelta,
  assistantStreamStatus,
  assistantStreamOptions,
  assistantStreamFinished,
  assistantStreamFailed,
  setChatMessageFeedbackStatus,
  autoMapStreamStatus,
  applySemanticRefresh,
  markPreparedWorkspaceContextUpdating,
  applyPreparedWorkspaceContext,
  autoMapSemanticPrepared,
  failPreparedWorkspaceContext,
  toggleSource,
  selectTarget,
  selectAllSources,
  clearSources,
  clearTargets,
  setDrivingTable,
  setRelationships,
  approveRelationshipCandidate,
  rejectRelationshipCandidate,
  setSourceFilterConditions,
  addDerivedSource,
  updateDerivedSource,
  removeDerivedSource,
  toggleDerivedSource,
  clearDerivedSources,
  openPendingDerivedSourceDraft,
  acknowledgePendingDerivedSourceDraft,
  dismissPendingDerivedSourceDraft,
  sourceReconciliationAcknowledged,
  resetChatSession,
  restoreChatSession,
  loadMappingWorkspaceSnapshot,
  hydrateBuilderSession,
  resetBuilderForNewMapping,
  setActiveProjectIdentity,
  clearOpenSttmNavigation,
  sheetCandidateValidated,
  sheetCandidateRevalidated,
  selectJoinReviewSources,
  saveReviewedJoin,
  sheetCandidateInvalidated,
  sheetCandidateColumnCorrected,
  undoSheetSuggestion,
  initializeMappings,
  ensureTargetMappings,
  editUnassignedSqlExpression,
  omitUnassignedSqlExpression,
  assignUnassignedSqlExpression,
  updateMapping,
  cancelPendingManualMappingEdits,
  commitPendingManualMappingEdits,
  stageDeepTransformationReview,
  applyPendingAiMappingReview,
  skipPendingAiMappingReview,
  applyAllPendingAiMappingReviews,
  toggleMappingSelection,
  selectAllMappings,
  bulkMarkMapped,
  bulkClearMappings,
  setPreProcessModalOpen,
  setMappingSql,
  setMappingPreviewSql,
  setMappingSqlVariant,
  setPublishedMappingIdentity,
  setCompiledMappingResult,
  setSqlValidatedSignature,
  applyParsedSqlWorkspace,
} = sttmBuilderSlice.actions;

export default sttmBuilderSlice.reducer;
