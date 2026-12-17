import { sha256 } from '@noble/hashes/sha256';
import type { JoinConfig } from '../types/sttm.types';
import { referencedSqlProjectValues } from '../mapping/project-attribute-utils';
import type { SttmBuilderState } from '../store/sttm-builder-slice';
import { resolveSelectedSourceTables, resolveSelectedTargetTable } from './sttm-selection-utils';
import { selectedDerivedClosure } from './derived-source-closure';
import { hydrateDerivedColumns } from './derived-source-columns';

function executableDerivedDefinitions(state: SttmBuilderState) {
  return hydrateDerivedColumns(selectedDerivedClosure(state.derivedSources ?? []), state.sourceAttributeGroups ?? []).map(item => ({
    id: item.id, name: item.sourceName, selected: Boolean(item.isSelected),
    definitionSourceId: item.definitionSourceId ?? null,
    parents: [...(item.parentDerivedSourceIds ?? item.derivedSourceIds ?? [])].sort(),
    sql: item.sqlText ?? '', definition: item.definitionSql ?? '', scope: item.queryScope ?? {},
    view: item.sqlText?.trim() ? null : item.physicalViewName ?? null,
    outputs: item.outputColumns ?? item.previewColumns?.map(column => ({
      name: column.name, data_type: column.dataType, is_primary_key: column.isPrimaryKey,
    })) ?? [],
    semantics: item.columnSemantics ?? [], grain: item.grain ?? null, keys: item.keys ?? [],
  })).sort((left, right) => left.id.localeCompare(right.id));
}

export function validationDigest(value: unknown): string {
  const stable = (item: unknown): unknown => Array.isArray(item) ? item.map(stable)
    : item && typeof item === 'object' ? Object.fromEntries(Object.entries(item).sort(([a],[b])=>a.localeCompare(b)).map(([key,value])=>[key,stable(value)])) : item;
  return Array.from(sha256(new TextEncoder().encode(JSON.stringify(stable(value)))),byte=>byte.toString(16).padStart(2,'0')).join('');
}
export type SourceValidation = {contextSignature:string; previewKey:string; valid:boolean; synced:boolean};
/** Executable dependencies only: navigation, review flags and model prose are irrelevant. */
export function selectionValidationSignature(state: SttmBuilderState, includeProjectValues = true): string {
  const tables=resolveSelectedSourceTables({...state,sources:state.sources??[],sourceDatabases:state.sourceDatabases??[]});
  const identity=(id:string|null|undefined)=>{
    const source=tables.find(table=>table.tableId===id);
    return source&&!source.tableId.startsWith('sql-instance:')?source.qualifiedName:id??null;
  };
  const table=(item:typeof tables[number])=>({id:identity(item.tableId),name:item.qualifiedName});
  return validationDigest({version:1,project:state.activeProjectId,target:resolveSelectedTargetTable({...state,targets:state.targets??[],targetDatabases:state.targetDatabases??[]})?.qualifiedName,
    sources:tables.map(table).sort((a,b)=>String(a.id).localeCompare(String(b.id))),driver:identity(state.drivingTableId),
    derived:executableDerivedDefinitions(state),
    joins:(state.relationships??[]).map(item=>({left:identity(item.leftTableId),right:identity(item.rightTableId),type:item.joinType??'INNER',conditions:(item.conditions??[]).map((condition,index)=>({left:condition.leftColumn??'',right:condition.rightColumn??'',operator:condition.operator??'=',connector:index?condition.connector??'AND':null})),predicate:item.sqlPredicate??null})).sort((a,b)=>JSON.stringify(a).localeCompare(JSON.stringify(b))),
    sql:state.sourceQuerySql??'',filters:state.sourceFilterSql??'',groupBy:state.sourceGroupBySql??'',orderBy:state.sourceOrderBySql??'',modifiers:state.sourceQueryModifiers??{},
    values:includeProjectValues ? (state.validationValuesSignature??firmValuesSignature([])) : undefined,
  });
}
/** Follow only joins that can actually attach to the SELECT's driving relation. */
export function sourcePreparationJoinPlan(tableIds: string[], joins: JoinConfig[], drivingTableId?: string | null) {
  const available = new Set(tableIds);
  const seed = [drivingTableId, joins[0]?.leftTableId, tableIds[0]]
    .find((id): id is string => Boolean(id && available.has(id)));
  const connected = new Set(seed ? [seed] : []);
  type ConnectedJoin = JoinConfig & {leftTableId: string; rightTableId: string};
  const attached: Array<{join: ConnectedJoin; attachRight: boolean}> = [];
  const remaining = joins.filter((join): join is ConnectedJoin => Boolean(
    join.leftTableId && available.has(join.leftTableId) && join.rightTableId && available.has(join.rightTableId)
      && (join.sqlPredicate || join.conditions?.some(term => term.leftColumn && term.rightColumn)),
  ));
  while (remaining.length) {
    const index = remaining.findIndex(join => connected.has(join.leftTableId) !== connected.has(join.rightTableId));
    if (index === -1) break;
    const [join] = remaining.splice(index, 1);
    const attachRight = connected.has(join.leftTableId);
    connected.add(attachRight ? join.rightTableId : join.leftTableId);
    attached.push({join, attachRight});
  }
  return { seed, connected, attached };
}

/** Source validation is independent of the destination and unused physical selections. */
export function sourcePreparationSignature(state: SttmBuilderState, includeProjectValues = true): string {
  const tables = resolveSelectedSourceTables({...state, sources: state.sources ?? [], sourceDatabases: state.sourceDatabases ?? []});
  const derived = (state.derivedSources ?? []).filter(item => item.isSelected);
  const physical = new Map(tables.map(table => [table.tableId, table.qualifiedName]));
  const identity = (id?: string) => id && (id.startsWith('sql-instance:') ? id : physical.get(id) ?? id);
  const plan = sourcePreparationJoinPlan([...physical.keys(), ...derived.map(item => item.id)],
    state.relationships ?? [], state.drivingTableId);
  const query = [state.sourceQuerySql ?? '', state.sourceFilterSql ?? '', state.sourceGroupBySql ?? '', state.sourceOrderBySql ?? ''];
  const definitions = executableDerivedDefinitions(state);
  const modifiers = state.sourceQueryModifiers ?? {};
  const usesValues = includeProjectValues && referencedSqlProjectValues(
    [...query, ...Object.values(modifiers), ...definitions.flatMap(item => [item.sql, item.definition]),
      ...plan.attached.map(({join}) => join.sqlPredicate ?? '')].join('\n'),
  ).length > 0;
  return validationDigest({
    version: 'source-preparation-v1', project: state.activeProjectId,
    driver: identity(plan.seed),
    sources: [...plan.connected].map(id => [identity(id), physical.get(id) ?? null]),
    joins: plan.attached.map(({join}) => ({
      left: identity(join.leftTableId), right: identity(join.rightTableId), type: join.joinType ?? 'INNER',
      terms: (join.conditions ?? []).filter(term => term.leftColumn && term.rightColumn).map((term, index) => ({
        left: term.leftColumn, right: term.rightColumn, operator: term.operator ?? '=', connector: index ? term.connector ?? 'AND' : null,
      })), predicate: join.sqlPredicate ?? null,
    })),
    definitions, query, modifiers,
    values: usesValues ? state.validationValuesSignature ?? firmValuesSignature([]) : null,
  });
}

export function readSourceValidation(history: unknown): SourceValidation|null {
  if(!Array.isArray(history))return null;
  const record=[...history].reverse().find(item=>item?.kind==='source_selection_validation');
  return record&&typeof record.contextSignature==='string'&&typeof record.previewKey==='string'&&typeof record.valid==='boolean'&&typeof record.synced==='boolean'
    ? {contextSignature:record.contextSignature,previewKey:record.previewKey,valid:record.valid,synced:record.synced}:null;
}

/** Ignore timestamps and display-only metadata when checking executable Values. */
export function firmValuesSignature(values: Array<Record<string, unknown>>): string {
  return validationDigest(values.map(item=>({id:item.attribute_id??null,name:item.attribute_name??item.name??null,
    type:item.attribute_type??null,value:item.attribute_value??item.value??null,status:item.status??null,
    placeholder:item.placeholder??null,resolution:item.resolution_state??item.resolved??null}))
    .sort((a,b)=>JSON.stringify(a).localeCompare(JSON.stringify(b))));
}
