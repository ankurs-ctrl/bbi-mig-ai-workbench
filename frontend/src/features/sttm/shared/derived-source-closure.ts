import type { DerivedSource } from "../types/sttm.types";
import { relationAliasFor } from "../mapping/relation-alias";

/** Keep dependencies durable without selecting them into the outer query. */
export function selectedDerivedClosure(sources: DerivedSource[]): DerivedSource[] {
  const byId = new Map(sources.map((source) => [source.id, source]));
  if (byId.size !== sources.length) throw new Error("Duplicate derived-source identity");
  const selected = new Map<string, DerivedSource>();
  const visiting = new Set<string>();
  const visit = (source: DerivedSource) => {
    if (selected.has(source.id)) return;
    if (visiting.has(source.id)) throw new Error(`Cyclic CTE dependency: ${source.sourceName}`);
    visiting.add(source.id);
    if (source.definitionSourceId) {
      const definition = byId.get(source.definitionSourceId);
      if (!definition || definition.definitionSourceId || source.sqlText?.trim() || source.physicalViewName?.trim()
        || (!definition.sqlText?.trim() && !definition.physicalViewName?.trim())) {
        throw new Error(`Invalid shared CTE definition for ${source.sourceName}`);
      }
    }
    const parents = new Set(source.parentDerivedSourceIds ?? source.derivedSourceIds ?? []);
    if (source.definitionSourceId) parents.add(source.definitionSourceId);
    for (const id of parents) {
      const parent = byId.get(id);
      if (!parent) throw new Error(`Missing CTE dependency for ${source.sourceName}: ${id}`);
      visit(parent);
    }
    visiting.delete(source.id);
    selected.set(source.id, source);
  };
  sources.filter((source) => source.isSelected).forEach(visit);
  return Array.from(selected.values());
}

export function workspaceDerivedSources(sources: DerivedSource[]) {
  return selectedDerivedClosure(sources).map(source => ({
    id: source.id, name: source.sourceName, is_selected: Boolean(source.isSelected),
    alias: relationAliasFor(source.id, source.sourceName), physical_view_name: source.physicalViewName,
    ...(source.definitionSourceId ? { definition_source_id: source.definitionSourceId } : {}),
    sql_text: source.sqlText, table_ids: source.tableIds ?? [],
    base_source_tables: source.baseSourceTables ?? [],
    parent_derived_source_ids: source.parentDerivedSourceIds ?? source.derivedSourceIds ?? [],
    definition_sql: source.definitionSql, query_scope: source.queryScope ?? {},
    output_columns: source.outputColumns ?? [], column_semantics: source.columnSemantics ?? [],
    semantic_projection: source.semanticProjection ?? {}, semantic_quality: source.semanticQuality,
    purpose: source.purpose, business_description: source.businessDescription,
    grain: source.grain, keys: source.keys ?? [],
    selected_columns_by_table: source.selectedColumnsByTable ?? {}, filters: source.filters ?? [],
  }));
}
/** Include shared definitions in compiler graphs without selecting them as outer joins. */
export function selectedDerivedRelations(sources: DerivedSource[]): DerivedSource[] {
  return selectedDerivedClosure(sources);
}

/** SQL-to-UI identity evidence belongs to definitions, never their SQL-less occurrences. */
export function derivedParseDescriptors(sources: DerivedSource[]) {
  return selectedDerivedRelations(sources).filter(source => !source.definitionSourceId).map(source => ({
    relation_id: source.id,
    alias: relationAliasFor(source.id, source.sourceName),
    sql_text: source.sqlText ?? null,
    definition_sql: source.definitionSql ?? null,
    query_scope: source.queryScope ?? null,
    original_cte_name: String(source.queryScope?.name_sql ?? source.queryScope?.name ?? source.sourceName),
  }));
}
