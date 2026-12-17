import type { AutoMapCandidate, AutoMapSuggestion } from "@/types/api-contract";
import type { MappingState } from '@/features/sttm/types/sttm.types';
import { renderSqlIdentifier, sqlIdentifierParts, sqlIdentifierSuffixMatches } from '@/features/sttm/shared/sql-identifiers';

/** Append target placeholders without replacing saved rows or accepting old AI results. */
export function missingTargetMappings(existing: MappingState[], targets: MappingState[]): MappingState[] {
  const seenIds = new Set(existing.map(row => row.id));
  const rows = [...existing];
  const missing: MappingState[] = [];
  for (const target of targets) {
    if (rows.some(row => rowTargetsColumn(row, target.targetColumn))) continue;
    let id = target.id;
    let suffix = 1;
    while (seenIds.has(id)) id = `${target.id}:missing:${suffix++}`;
    const row = {...target, id};
    missing.push(row);
    rows.push(row);
    seenIds.add(id);
  }
  return missing;
}

export function savedMappingEvidence(row: Record<string, unknown>) {
  const strings = (lower: string, upper: string) => {
    const value = row[lower] ?? row[upper];
    return Array.isArray(value) ? value.map(String) : [];
  };
  return {
    proposedSqlSource: typeof row.proposed_sql_source === 'string' ? row.proposed_sql_source : null,
    draftIssues: (Array.isArray(row.draft_issues) ? row.draft_issues : []) as MappingState['draftIssues'],
    reconciliationWarnings: strings('reconciliation_warnings', 'RECONCILIATION_WARNINGS'),
    descriptionEdited: row.description_edited === true,
    aiGeneration: row.ai_generation && typeof row.ai_generation === "object"
      && typeof (row.ai_generation as Record<string, unknown>).generationId === "string"
      && ["applied", "replaced", "unchanged", "held", "unsupported"].includes(String((row.ai_generation as Record<string, unknown>).outcome))
      ? row.ai_generation as MappingState["aiGeneration"] : null,
    aiCandidates: (Array.isArray(row.ai_candidates) ? row.ai_candidates : []) as AutoMapCandidate[],
    aiSuggestions: (Array.isArray(row.ai_suggestions) ? row.ai_suggestions : []) as AutoMapSuggestion[],
    selectedAiCandidateId: typeof row.selected_ai_candidate_id === "string" ? row.selected_ai_candidate_id : null,
    aiReviewStatus: (["unreviewed", "confirmed", "edited"].includes(String(row.ai_review_status))
      ? row.ai_review_status : null) as MappingState["aiReviewStatus"],
    validation: row.validation && typeof row.validation === "object" ? row.validation as MappingState["validation"] : null,
    aiUndoSnapshot: row.ai_undo_snapshot && typeof row.ai_undo_snapshot === "object"
      ? row.ai_undo_snapshot as Partial<MappingState> : null,
    unmatchedReason: (row.unmatched_reason ?? row.UNMATCHED_REASON ?? null) as string | null,
    candidateSourceColumns: strings('candidate_source_attributes', 'CANDIDATE_SOURCE_ATTRIBUTES'),
    usedInferenceIds: strings('used_inference_ids', 'USED_INFERENCE_IDS'),
    usedRecommendationIds: strings('used_recommendation_ids', 'USED_RECOMMENDATION_IDS'),
    usedLearningIds: strings('used_learning_ids', 'USED_LEARNING_IDS'),
  };
}

/** Legacy reopen may already have dropped row reasons; show the saved run as diagnostics only. */
export function savedRunBlockers(rows: MappingState[], outcome: Record<string, unknown> | null): string[] {
  const unresolved = rows.filter(row => row.transformationClassification === 'unresolved');
  const mappings = outcome?.mappings;
  if (!mappings || typeof mappings !== 'object' || Array.isArray(mappings)) return [];
  return Array.from(new Set(Object.entries(mappings).flatMap(([target, value]) => {
    if (!unresolved.some(row => row.targetColumn === target || sqlIdentifierSuffixMatches(target, row.targetColumn))) return [];
    if (!value || typeof value !== 'object') return [];
    const reason = (value as Record<string, unknown>).unmatched_reason;
    return typeof reason === 'string' && reason ? [reason] : [];
  })));
}
function rowTargetsColumn(row: MappingState, name: string): boolean {
  return row.targetColumn === name
    || sqlIdentifierSuffixMatches(row.targetSqlName || row.targetColumn, renderSqlIdentifier([name]));
}

export function bindImportedExpression(row: MappingState, target: MappingState): MappingState {
  return {
    ...row,
    importedProjectionSqlName: row.importedProjectionSqlName || row.targetSqlName || row.targetColumn,
    targetColumn: target.targetColumn,
    targetType: target.targetType,
    targetSqlName: renderSqlIdentifier([target.targetColumn]),
    targetOrdinal: target.targetOrdinal,
    validation: null,
  };
}

/** Resolve SQL output aliases against the physical target contract. */
export function reconcileUploadedTargets(
  rows: MappingState[],
  targets: MappingState[],
  isDefined: (row: MappingState) => boolean,
  unassigned: MappingState[] = [],
): MappingState[] {
  const uploaded = rows.filter(row => row.id.startsWith("upload:"));
  if (!uploaded.length || !targets.length) return rows;
  const catalog = new Map(targets.map(target => [target.targetColumn, target]));
  const candidates = new Map<string, { exact: MappingState[]; folded: MappingState[]; prefixed: MappingState[] }>();
  const uniqueFoldedTarget = (alias: string) => {
    const matches = targets.filter(target => target.targetColumn.toUpperCase() === alias.toUpperCase());
    return matches.length === 1 ? matches[0].targetColumn : null;
  };
  for (const row of uploaded) {
    const identity = sqlIdentifierParts(row.targetSqlName || row.targetColumn);
    const exactName = identity.length === 1 && catalog.has(identity[0]) ? identity[0]
      : !row.targetSqlName && catalog.has(row.targetColumn) ? row.targetColumn : null;
    const foldedName = !exactName && identity.length === 1
      ? uniqueFoldedTarget(identity[0]) : null;
    const alias = /^xxx(.+)$/i.exec(row.targetColumn)?.[1];
    const name = exactName ?? foldedName ?? (alias ? uniqueFoldedTarget(alias) : null);
    if (!name) continue;
    const group = candidates.get(name) ?? { exact: [], folded: [], prefixed: [] };
    group[exactName ? "exact" : foldedName ? "folded" : "prefixed"].push(row);
    candidates.set(name, group);
  }

  const manual = rows.filter(row => !row.id.startsWith("upload:"));
  const resolved = new Map<MappingState, MappingState>();
  for (const [name, group] of candidates) {
    const preferred = group.exact.length ? group.exact : group.folded.length ? group.folded : group.prefixed;
    if (preferred.length !== 1 || manual.some(row =>
      rowTargetsColumn(row, name) && isDefined(row))) continue;
    const row = preferred[0];
    const target = catalog.get(name)!;
    const bound = bindImportedExpression(row, target);
    const unchanged = row.targetColumn === bound.targetColumn && row.targetType === bound.targetType
      && sqlIdentifierParts(row.targetSqlName || row.targetColumn)[0] === name;
    resolved.set(row, unchanged ? row : bound);
  }
  const replacements = Array.from(resolved.values());
  const result = rows.flatMap(row => {
    const imported = resolved.get(row);
    if (row.id.startsWith("upload:")) {
      if (!imported && isDefined(row)) unassigned.push(row);
      return imported ? [imported] : [];
    }
    return !isDefined(row) && replacements.some(candidate => rowTargetsColumn(row, candidate.targetColumn)) ? [] : [row];
  });
  return result.length === rows.length && result.every((row, index) => row === rows[index]) ? rows : result;
}
