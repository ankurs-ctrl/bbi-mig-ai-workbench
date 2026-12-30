"use client";
import { rowMappingStatus } from '../shared/row-validation-state';
import { sourcePreparationSignature } from "../shared/validation-context";
import { setSourceValidation } from "../store/sttm-builder-slice";
import { selectSheetCandidate as selectSheetCandidateThunk, undoSheetSuggestion as undoSheetSuggestionAction, selectJoinReviewSources as selectJoinReviewSourcesAction, saveReviewedJoin as saveReviewedJoinAction, sheetCandidateColumnCorrected } from "@/features/sttm/store/sttm-builder-slice";
import { columnSuggestion, correctedCandidate, selectedRowCandidate } from "@/features/sttm/mapping/mapping-review-model";

import { createContext, useContext, useEffect, useMemo, useRef, useState, useCallback } from "react";
import { usePathname } from "next/navigation";
import { useStore } from "react-redux";
import type { RootState } from "@/store/store";
import { dbService } from "@/services/dbService";
import { preparedContextService } from "@/services/preparedContextService";
import { authService, getAuthenticatedReadScope } from "@/services/authService";
import { isEmptyTargetPlaceholder } from "@/features/sttm/mapping/authored-sql-key";
import { durableDerivedColumns } from "@/features/sttm/shared/derived-source-columns";
import { workspaceDerivedSources } from "@/features/sttm/shared/derived-source-closure";
import { joinConnectorPayload } from "@/features/sttm/source-target/join-predicate";
import { getSttmBuilderAssistantPage } from "@/features/sttm/shared/sttm-builder-routes";
import { useAppDispatch, useAppSelector } from "@/store/hooks";
import {
  abortPendingEvaluateSignals,
  clearAssistantSignalsForContext,
  evaluateFirRecommendations,
  fetchDatabases,
  fetchSchemas,
  fetchTables,
  fetchAttributes,
  fetchSelectedTableCounts,
  fetchDerivedSources,
  fetchRelationships,
  runAutoMap as runAutoMapThunk,
  sendChatMessage as sendChatMessageThunk,
  submitChatFeedback as submitChatFeedbackThunk,
  respondToAssistantSignal as respondToAssistantSignalThunk,
  toggleSource as toggleSourceAction,
  selectTarget as selectTargetAction,
  selectAllSources as selectAllSourcesAction,
  clearSources as clearSourcesAction,
  clearTargets as clearTargetsAction,
  setDrivingTable as setDrivingTableAction,
  setRelationships as setRelationshipsAction,
  approveRelationshipCandidate as approveRelationshipCandidateAction,
  rejectRelationshipCandidate as rejectRelationshipCandidateAction,
  setSourceFilterConditions as setSourceFilterConditionsAction,
  addDerivedSource as addDerivedSourceAction,
  updateDerivedSource as updateDerivedSourceAction,
  removeDerivedSource as removeDerivedSourceAction,
  toggleDerivedSource as toggleDerivedSourceAction,
  clearDerivedSources as clearDerivedSourcesAction,
  openPendingDerivedSourceDraft as openPendingDerivedSourceDraftAction,
  acknowledgePendingDerivedSourceDraft as acknowledgePendingDerivedSourceDraftAction,
  dismissPendingDerivedSourceDraft as dismissPendingDerivedSourceDraftAction,
  sourceReconciliationAcknowledged as sourceReconciliationAcknowledgedAction,
  resetChatSession as resetChatSessionAction,
  restoreChatSession as restoreChatSessionAction,
  applySemanticRefresh as applySemanticRefreshAction,
  markPreparedWorkspaceContextUpdating,
  applyPreparedWorkspaceContext,
  failPreparedWorkspaceContext,
  initializeMappings as initializeMappingsAction,
  ensureTargetMappings as ensureTargetMappingsAction,
  updateMapping as updateMappingAction,
  cancelPendingManualMappingEdits as cancelPendingManualMappingEditsAction,
  commitPendingManualMappingEdits as commitPendingManualMappingEditsAction,
  acceptPendingAiMappingReviews,
  skipPendingAiMappingReview as skipPendingAiMappingReviewAction,
  toggleMappingSelection as toggleMappingSelectionAction,
  selectAllMappings as selectAllMappingsAction,
  bulkMarkMapped as bulkMarkMappedAction,
  bulkClearMappings as bulkClearMappingsAction,
  setPreProcessModalOpen as setPreProcessModalOpenAction,
  setMappingSql as setMappingSqlAction,
  setMappingPreviewSql as setMappingPreviewSqlAction,
  setMappingSqlVariant as setMappingSqlVariantAction,
  setCompiledMappingResult as setCompiledMappingResultAction,
  applyParsedSqlWorkspace as applyParsedSqlWorkspaceAction,
  updateAssistantPreferences as updateAssistantPreferencesThunk,
  hydrateBuilderSession,
  openSttmFromBackend,
  setActiveProjectIdentity as setActiveProjectIdentityAction,
  snapshotFromState,
  selectAuthoredSqlIsCurrent,
  preparedWorkspaceSnapshot,
  type PersistedSttmBuilderSession,
  type SttmBuilderState,
  autoMapCompletionMessage,
  autoMapBudgetSkippedCount,
  autoMapBudgetSkipNotice,
} from "@/features/sttm/store/sttm-builder-slice";
import { autosaveSttm, getPostSaveJobStatus } from "@/services/projectService";
import {
  resolveSelectedSourceTables,
  resolveSelectedTargetTable,
} from "@/features/sttm/shared/sttm-selection-utils";
import type {
  AutoMapCompletionNotice,
  DerivedSource,
  JoinConfig,
  RuleGroup,
  SelectionSide,
  TableNode,
  SttmBuilderContextValue as ContextValue,
} from "@/features/sttm/types/sttm.types";
import type { SemanticLevel } from "@/types/api-contract";
import { consumeExplicitNewDraftIntent, hasExplicitNewDraftIntent } from "./sttm-session-intent";

const SttmBuilderContext = createContext<ContextValue | null>(null);
// v7 scopes browser drafts by user + project + mapping + immutable snapshot.
// Saved workspaces always hydrate from the backend; scoped browser state is a
// recovery aid and never outranks a published snapshot.
const STTM_BUILDER_SESSION_BASE_KEY = "sttm-builder-session-v7";

/**
 * Build a storage key scoped by project and STTM IDs.
 * Format: sttm-builder-session-v6::{userId}::{projectId}::{sttmId}
 * Falls back to base key for truly new sessions with no IDs yet.
 */
function getScopedStorageKey(
  userId: string | null,
  projectId: string | null,
  sttmId: string | null,
  snapshotId?: string | null,
): string {
  const owner = userId || "anonymous";
  if (projectId && sttmId) {
    return `${STTM_BUILDER_SESSION_BASE_KEY}::${owner}::${projectId}::${sttmId}::${snapshotId || "draft"}`;
  }
  return `${STTM_BUILDER_SESSION_BASE_KEY}::${owner}::new`;
}

function getActiveWorkspacePointerKey(userId: string | null): string {
  return `${STTM_BUILDER_SESSION_BASE_KEY}::${userId || "anonymous"}::active`;
}

const BROWSER_INLINE_ARTIFACT_LIMIT_BYTES = 32 * 1024;

function keepSmallBrowserArtifact(value: string): string {
  if (!value) return "";
  return new TextEncoder().encode(value).byteLength <= BROWSER_INLINE_ARTIFACT_LIMIT_BYTES
    ? value
    : "";
}

function compactPersistedSessionForBrowser(
  session: PersistedSttmBuilderSession,
): PersistedSttmBuilderSession {
  return {
    ...session,
    // These catalogs are reloadable metadata, not user-authored state.
    sourceDatabases: [],
    targetDatabases: [],
    chatMessages: session.chatMessages.slice(-12).map((message) => ({
      ...message,
      content: message.content.slice(0, 12_000),
      streamingSql: message.streamingSql
        ? keepSmallBrowserArtifact(message.streamingSql)
        : undefined,
      traceSteps: message.traceSteps?.slice(-8),
    })),
    assistantSignals: session.assistantSignals.slice(-20),
    assistantInferences: session.assistantInferences.slice(-20),
    semanticContextItems: null,
    semanticLineage: [],
    semanticDatahubContext: null,
    pendingDerivedSourceDraft: null,
    derivedSources: session.derivedSources.map((source) => ({
      ...source,
      sqlText: source.sqlText ? keepSmallBrowserArtifact(source.sqlText) : undefined,
      semanticProjection: undefined,
      previewRows: undefined,
    })),
    mappingSql: keepSmallBrowserArtifact(session.mappingSql),
    mappingPreviewSql: keepSmallBrowserArtifact(session.mappingPreviewSql),
    compiledMappingSql: keepSmallBrowserArtifact(session.compiledMappingSql),
    compiledMappingScriptSql: keepSmallBrowserArtifact(session.compiledMappingScriptSql ?? ""),
    compiledMappingPreviewSql: keepSmallBrowserArtifact(
      session.compiledMappingPreviewSql,
    ),
  };
}

function pruneObsoleteWorkspaceDrafts(currentStorageKey: string): void {
  const segments = currentStorageKey.split("::");
  if (segments.length < 5) return;
  const workspacePrefix = `${segments.slice(0, -1).join("::")}::`;
  for (let index = window.localStorage.length - 1; index >= 0; index -= 1) {
    const key = window.localStorage.key(index);
    if (key && key !== currentStorageKey && key.startsWith(workspacePrefix)) {
      window.localStorage.removeItem(key);
    }
  }
}

function persistBrowserWorkspace(
  storageKey: string,
  session: PersistedSttmBuilderSession,
): void {
  const serialized = JSON.stringify(session);
  try {
    window.localStorage.setItem(storageKey, serialized);
    return;
  } catch {
    // Snapshot IDs change as the workspace evolves. Reclaim superseded
    // recovery copies first, then fall back to a compact handle-rich record.
    pruneObsoleteWorkspaceDrafts(storageKey);
    try {
      window.localStorage.setItem(storageKey, serialized);
      return;
    } catch {
      const compact = compactPersistedSessionForBrowser(session);
      try {
        window.localStorage.setItem(storageKey, JSON.stringify(compact));
        return;
      } catch {
        // Backend autosave is authoritative. Keeping a partial or stale local
        // snapshot is worse than requiring a clean restore from the backend.
        window.localStorage.removeItem(storageKey);
      }
    }
  }
}

// Debounce times for different state categories
const CRITICAL_STATE_DEBOUNCE_MS = 5000;   // coalesce durable editing bursts
const CRITICAL_STATE_MAX_WAIT_MS = 30000; // bound recovery lag during continuous edits
const NON_CRITICAL_STATE_DEBOUNCE_MS = 5000; // chat, semantic context
const SELECTION_METADATA_DEBOUNCE_MS = 750;
const PREPARED_CONTEXT_DEBOUNCE_MS = 750;
const PREPARED_CONTEXT_SESSION_KEY = "sttm-prepared-context-v2";
const PREPARED_CONTEXT_CHANNEL = "sttm-prepared-context-v2";

export function completedConversationFingerprint(messages: SttmBuilderState["chatMessages"]) {
  const completed = messages.filter(message => !message.isStreaming && message.status !== "failed");
  let lastAnswer = completed.length - 1;
  while (lastAnswer >= 0 && completed[lastAnswer].role !== "assistant") lastAnswer -= 1;
  // Persist a turn once its answer finishes, not once for the question and
  // again for the answer. The next dirty snapshot still captures full history.
  return completed.slice(0, lastAnswer + 1).map(message => ({role: message.role, content: message.content}));
}

export function durableWorkspaceState(state: SttmBuilderState): SttmBuilderState {
  return {
    ...state,
    mappings: state.mappings.map(mapping => state.pendingManualEditSnapshots[mapping.id] ?? mapping),
  };
}

export function semanticWorkspaceFingerprint(liveState: SttmBuilderState): string {
  const state = durableWorkspaceState(liveState);
  const derivedColumns = durableDerivedColumns(state.derivedSources, state.sourceAttributeGroups);
  const selectedSources = resolveSelectedSourceTables(state)
    .map((table) => table.qualifiedName)
    .sort();
  const selectedTarget = resolveSelectedTargetTable(state)?.qualifiedName ?? null;
  const selectedColumns = state.sourceAttributeGroups
    .map((group) => ({
      table: group.qualifiedName,
      columns: group.columns
        .filter((column) => column.selected)
        .map((column) => column.name ?? "")
        .filter(Boolean)
        .sort(),
    }))
    .filter((group) => group.columns.length)
    .sort((left, right) => left.table.localeCompare(right.table));
  const mappings = state.mappings.map((persisted, targetOrdinal) => {
    if (isEmptyTargetPlaceholder(persisted)) return null;
    return {
      id: persisted.id,
      targetColumn: persisted.targetColumn,
      targetType: persisted.targetType,
      sourceColumns: persisted.sourceColumns ?? (persisted.sourceColumn ? [persisted.sourceColumn] : []),
      sourceDependencies: persisted.sourceDependencies ?? [],
      sourceType: persisted.sourceType,
      mappingMode: persisted.mappingMode ?? "source",
      constantValue: persisted.constantValue ?? null,
      attributeName: persisted.attributeName ?? null,
      expression: persisted.expression,
      ...(persisted.selectedFirmValueNames
        ? { selectedFirmValueNames: persisted.selectedFirmValueNames }
        : {}),
      rule: persisted.rule,
      status: rowMappingStatus(persisted),
      nlRule: persisted.nlRule ?? null,
      ...(persisted.libraryRuleId
        ? {
            libraryRuleId: persisted.libraryRuleId,
            libraryRuleName: persisted.libraryRuleName ?? null,
            libraryRuleVersion: persisted.libraryRuleVersion ?? null,
          }
        : {}),
      loadOrder: persisted.loadOrder ?? null,
      description: persisted.description ?? null,
      targetOrdinal: persisted.targetOrdinal ?? targetOrdinal,
      confidenceScore: persisted.confidenceScore ?? null,
      confidenceReason: persisted.confidenceReason ?? null,
      unmatchedReason: persisted.unmatchedReason ?? null,
      candidateSourceColumns: persisted.candidateSourceColumns ?? [],
      manuallySaved: persisted.manuallySaved ?? false,
      learningOrigin: persisted.learningOrigin ?? null,
      manuallyEditedAfterAutoMap: persisted.manuallyEditedAfterAutoMap ?? false,
      valueBindingIds: persisted.valueBindingIds ?? [],
      transformationClassification: persisted.transformationClassification ?? null,
      precedentDecision: persisted.precedentDecision ?? null,
      precedentMappingId: persisted.precedentMappingId ?? null,
      overrideEvidence: persisted.overrideEvidence ?? [],
      usedInferenceIds: persisted.usedInferenceIds ?? [],
      usedRecommendationIds: persisted.usedRecommendationIds ?? [],
      usedLearningIds: persisted.usedLearningIds ?? [],
    };
  }).filter(Boolean);
  return JSON.stringify({
    selectedSources,
    selectedTarget,
    selectedColumns,
    mappingIntent: state.mappingIntent,
    mappings,
    mappingSql: state.mappingSql,
    authoredSqlSemanticKey: state.authoredSqlSemanticKey,
    unresolvedSourceTables: state.unresolvedSourceTables,
    mappingPreviewSql: state.mappingPreviewSql,
    mappingSqlVariant: state.mappingSqlVariant,
    compiledMappingSql: state.compiledMappingSql,
    compiledMappingPreviewSql: state.compiledMappingPreviewSql,
    compiledMappingContextHash: state.compiledMappingContextHash,
    // A passed Compile & Validate is a durable publish gate; save it so it
    compiledMappingScriptSql: state.compiledMappingScriptSql,
    compiledMappingReady: state.compiledMappingReady,
    // survives reload (see mapping-validation.ts).
    sqlValidatedSignature: state.sqlValidatedSignature,
    drivingTableId: state.drivingTableId,
    relationships: state.relationships,
    derivedSources: state.derivedSources
      .map((source, index) => ({source, catalog: derivedColumns[index]}))
      .filter(({source}) => source.isSelected)
      .map(({source, catalog}) => ({
        id: source.id,
        name: source.sourceName,
        sqlText: source.sqlText ?? null,
        definitionSql: source.definitionSql ?? null,
        queryScope: source.queryScope ?? null,
        tableIds: source.tableIds ?? [],
        baseSourceTables: source.baseSourceTables ?? [],
        selectedColumnsByTable: source.selectedColumnsByTable ?? {},
        joins: source.joins ?? [],
        filters: source.filters ?? [],
        columns: catalog.columns,
        grain: source.grain ?? null,
        keys: source.keys ?? [],
        alias: source.alias ?? null,
        drivingTableId: source.drivingTableId ?? null,
        derivedSourceIds: source.derivedSourceIds ?? [],
        parentDerivedSourceIds: source.parentDerivedSourceIds ?? [],
        physicalViewName: source.physicalViewName ?? null,
        purpose: source.purpose ?? null,
        businessDescription: source.businessDescription ?? null,
        outputColumns: catalog.outputColumns,
        columnSemantics: source.columnSemantics ?? [],
        semanticProjection: source.semanticProjection ?? {},
        semanticQuality: source.semanticQuality ?? null,
        lineageDepth: source.lineageDepth ?? 0,
      })),
    selectedMappingIds: state.selectedMappingIds,
    sourceFilterSql: state.sourceFilterSql,
    sourceQueryModifiers: state.sourceQueryModifiers,
    sourceFilterGroups: state.sourceFilterGroups,
    sourceQuerySql: state.sourceQuerySql,
    sourceGroupBySql: state.sourceGroupBySql,
    sourceOrderBySql: state.sourceOrderBySql,
  });
}

function criticalWorkspaceFingerprint(liveState: SttmBuilderState): string {
  const state = durableWorkspaceState(liveState);
  return JSON.stringify({
    semantics: semanticWorkspaceFingerprint(state),
    outcome: state.autoMapOutcome ?? null,
    unassignedSqlExpressions: state.unassignedSqlExpressions,
    sourceValidation: state.sourceValidation,
    validationValuesSignature: state.validationValuesSignature,
    rowValidations: state.mappings.map(row=>({id:row.id,validation:row.validation})),
    draftMetadata: state.mappings.map(row => ({id: row.id, proposedSqlSource: row.proposedSqlSource,
      issues: row.draftIssues, reconciliation: row.reconciliationWarnings, descriptionEdited: row.descriptionEdited})),
    // Review data is durable without changing SQL or forcing semantic preparation.
    candidateReviews: state.mappings.filter(row => row.aiCandidates?.length || row.aiSuggestions?.length || row.aiReviewStatus || row.aiUndoSnapshot).map(row => ({id: row.id, candidates: row.aiCandidates,
      suggestions: row.aiSuggestions, selected: row.selectedAiCandidateId, review: row.aiReviewStatus, undo: row.aiUndoSnapshot})),
    conversationId: state.agentLogicalConversationId,
    // This triggers snapshot persistence, not semantic context preparation.
    // The backend's semantic equality guard keeps publication status intact.
    history: completedConversationFingerprint(state.chatMessages),
  });
}

function persistedWorkspaceSession(state: SttmBuilderState) {
  return {
    autoMapOutcome: state.autoMapOutcome,
    sourceDatabases: state.sourceDatabases,
    targetDatabases: state.targetDatabases,
    cacheMetadata: state.cacheMetadata,
    sources: state.sources,
    targets: state.targets,
    sourceInfo: state.sourceInfo,
    targetInfo: state.targetInfo,
    sourceAttributeGroups: state.sourceAttributeGroups,
    targetAttributeGroup: state.targetAttributeGroup,
    mappingSuggestions: state.mappingSuggestions,
    chatMessages: state.chatMessages,
    assistantSignals: state.assistantSignals,
    assistantInferences: state.assistantInferences,
    assistantUnreadCount: state.assistantUnreadCount,
    mappingIntent: state.mappingIntent,
    agentThreadId: state.agentThreadId,
    agentLogicalConversationId: state.agentLogicalConversationId,
    agentPhysicalThreadSegment: state.agentPhysicalThreadSegment,
    agentParentMessageId: state.agentParentMessageId,
    semanticBundleId: state.semanticBundleId,
    semanticBundleHash: state.semanticBundleHash,
    learningContextId: state.learningContextId,
    learningContextHash: state.learningContextHash,
    workspaceContextId: state.workspaceContextId,
    workspaceContextHash: state.workspaceContextHash,
    workspaceContextSnapshotHash: state.workspaceContextSnapshotHash,
    workspaceContextPendingSnapshotHash: state.workspaceContextPendingSnapshotHash,
    workspaceContextStatus: state.workspaceContextStatus,
    workspaceContextCacheStatus: state.workspaceContextCacheStatus,
    workspaceContextError: state.workspaceContextError,
    semanticBundleLabel: state.semanticBundleLabel,
    semanticLevel: state.semanticLevel,
    semanticStatus: state.semanticStatus,
    semanticViewName: state.semanticViewName,
    semanticContextSummary: state.semanticContextSummary,
    semanticContextItems: state.semanticContextItems,
    semanticLineage: state.semanticLineage,
    semanticDatahubContext: state.semanticDatahubContext,
    datahubStatus: state.datahubStatus,
    pendingDerivedSourceDraft: state.pendingDerivedSourceDraft,
    derivedSourceDraftRequested: state.derivedSourceDraftRequested,
    drivingTableId: state.drivingTableId,
    relationships: state.relationships,
    relationshipCandidates: state.relationshipCandidates,
    derivedSources: state.derivedSources,
    sourceFilterSql: state.sourceFilterSql,
    sourceFilterGroups: state.sourceFilterGroups,
    sourceQuerySql: state.sourceQuerySql,
    sourceGroupBySql: state.sourceGroupBySql,
    sourceOrderBySql: state.sourceOrderBySql,
    mappings: state.mappings,
    unassignedSqlExpressions: state.unassignedSqlExpressions,
    sourceQueryModifiers: state.sourceQueryModifiers,
    selectedMappingIds: state.selectedMappingIds,
    mappingSql: state.mappingSql,
    authoredSqlSemanticKey: state.authoredSqlSemanticKey,
    unresolvedSourceTables: state.unresolvedSourceTables,
    mappingPreviewSql: state.mappingPreviewSql,
    mappingSqlVariant: state.mappingSqlVariant,
    compiledMappingSql: state.compiledMappingSql,
    compiledMappingPreviewSql: state.compiledMappingPreviewSql,
    compiledMappingContextHash: state.compiledMappingContextHash,
    sqlValidatedSignature: state.sqlValidatedSignature,
    sourceValidation: state.sourceValidation,
    validationValuesSignature: state.validationValuesSignature,
    isPreProcessModalOpen: state.isPreProcessModalOpen,
    compiledMappingScriptSql: state.compiledMappingScriptSql,
    compiledMappingReady: state.compiledMappingReady,
    activeMappingId: state.activeMappingId,
    pendingAiMappingReviews: state.pendingAiMappingReviews,
    activeSttmId: state.activeSttmId,
    activeProjectId: state.activeProjectId,
    activeSttmName: state.activeSttmName,
    activeSttmDescription: state.activeSttmDescription,
    activeProjectName: state.activeProjectName,
    activeSnapshotId: state.activeSnapshotId,
    sessionSavedAt: new Date().toISOString(),
  };
}

export function SttmBuilderProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const pathname = usePathname();
  const dispatch = useAppDispatch();
  const store = useStore<RootState>();
  const state = useAppSelector((s) => s.sttmBuilder);
  const lastAssistantSignalSignature = useRef<string | null>(null);
  const signalEvaluationTimerRef = useRef<number | null>(null);
  const signalEvaluationInFlightRef = useRef(false);
  const queuedAssistantSignalEvaluationRef = useRef<{
    signature: string;
    activityType: string;
  } | null>(null);
  const preparedContextInFlightSignatureRef = useRef<string | null>(null);
  const lastPreparedContextSignatureRef = useRef<string | null>(null);
  const semanticRefreshInFlightSignatureRef = useRef<string | null>(null);
  const lastSemanticRefreshSignatureRef = useRef<string | null>(null);
  const backendHydrationAttemptRef = useRef<string | null>(null);
  const [sessionHydrated, setSessionHydrated] = useState(false);
  const sourceValidationSignature = useMemo(() => sourcePreparationSignature(state), [state]);
  const [editorGate, setEditorGate] = useState<{mappingId:string|null;contextSignature:string;validated:boolean;synced:boolean}|null>(null);
  const storedSourceValidation = state.sourceValidation ?? null;
  const sourcePreviewGate = editorGate?.mappingId === state.activeSttmId && editorGate.contextSignature === sourceValidationSignature ? editorGate : {
    validated: storedSourceValidation?.contextSignature === sourceValidationSignature && storedSourceValidation.valid,
    synced: storedSourceValidation?.contextSignature === sourceValidationSignature && storedSourceValidation.synced,
  };
  const setSourcePreviewGate = useCallback((gate: {validated:boolean;synced:boolean;contextSignature?:string;previewKey?:string;persist?:boolean}) => {
    const current = store.getState().sttmBuilder;
    const signature = sourcePreparationSignature(current);
    if (gate.contextSignature && gate.contextSignature !== signature) return;
    setEditorGate({mappingId:current.activeSttmId,contextSignature:signature,validated:gate.validated,synced:gate.synced});
    if (gate.persist) dispatch(setSourceValidation({contextSignature:signature,previewKey:gate.previewKey ?? '',valid:gate.validated,synced:gate.synced}));
  }, [dispatch,store]);
  // Held here rather than in the slice so it is never persisted with the
  // workspace, and outlives the mapping page if the user navigates away.
  // It belongs to the mapping that ran Auto-map and is shown only there.
  const [autoMapCompletionNotice, setAutoMapCompletionNotice] =
    useState<AutoMapCompletionNotice | null>(null);
  const latestAutoMapRequestRef=useRef<string|null>(null);
  const showAutoMapCompletionNotice = useCallback(
    (severity: AutoMapCompletionNotice["severity"], message: string, reviewCount = 0) => {
      const sttmId = store.getState().sttmBuilder.activeSttmId ?? null;
      setAutoMapCompletionNotice({ id: Date.now(), severity, message, reviewCount, sttmId });
    },
    [store],
  );
  // Track last persisted state signatures to avoid redundant writes
  const backendBaselineIdentityRef = useRef<string | null>(null);
  const lastNonCriticalStateSignatureRef = useRef<string | null>(null);
  const criticalPersistTimerRef = useRef<number | null>(null);
  const nonCriticalPersistTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (typeof window === "undefined" || typeof BroadcastChannel === "undefined") {
      return;
    }
    const channel = new BroadcastChannel(PREPARED_CONTEXT_CHANNEL);
    channel.onmessage = (event) => {
      const compact = event.data as {
        workspace_context_id?: string;
        snapshot_hash?: string;
      };
      if (
        !compact.workspace_context_id
        || !compact.snapshot_hash
        || (
          compact.snapshot_hash !== state.workspaceContextSnapshotHash
          && compact.snapshot_hash !== state.workspaceContextPendingSnapshotHash
        )
      ) {
        return;
      }
      void preparedContextService.get(compact.workspace_context_id)
        .then((prepared) => {
          dispatch(applyPreparedWorkspaceContext({
            context: prepared,
            snapshotHash: compact.snapshot_hash!,
          }));
        })
        .catch(() => {
          // The other tab may use a different authenticated access scope.
    });
  };
    return () => channel.close();
  }, [
    dispatch,
    state.workspaceContextPendingSnapshotHash,
    state.workspaceContextSnapshotHash,
  ]);
  const attributeHydrationSignatureRef = useRef<string | null>(null);
  const sourceAttributesInFlightRef = useRef<Set<string>>(new Set());
  const targetAttributesInFlightRef = useRef<Set<string>>(new Set());
  const relationshipHydrationSignatureRef = useRef<string | null>(null);
  const selectionMetadataTimerRef = useRef<number | null>(null);
  const semanticPrefetchTimerRef = useRef<number | null>(null);
  const backendAutosaveInFlightRef = useRef(false);
  const backendAutosaveActiveRef = useRef<{ sttmId: string; signature: string; revision: number } | null>(null);
  const lastBackendAutosaveAcknowledgementRef = useRef<{ sttmId: string; signature: string; revision: number } | null>(null);
  const backendAutosavePromiseRef = useRef<Promise<void> | null>(null);
  const backendAutosaveErrorRef = useRef<Error | null>(null);
  const persistenceRevisionRef = useRef(0);
  const activePostSaveJobRef = useRef<string | null>(null);
  const [workspacePersistenceStatus, setWorkspacePersistenceStatus] = useState<
    "idle" | "saving" | "saving_details" | "details_pending" | "saved" | "error"
  >("idle");
  const [workspacePersistenceError, setWorkspacePersistenceError] = useState<string | null>(null);
  const lastBackendAutosaveSignatureRef = useRef<string | null>(null);
  const pendingBackendAutosaveRef = useRef<{
    sttmId: string;
    payload: Parameters<typeof autosaveSttm>[1];
    signature: string;
    revision: number;
  } | null>(null);

  const trackPostSaveJob = useCallback(async (sttmId: string, jobId: string, revision: number) => {
    const isCurrent = () => activePostSaveJobRef.current === jobId
      && persistenceRevisionRef.current === revision;
    if (persistenceRevisionRef.current !== revision) return;
    activePostSaveJobRef.current = jobId;
    setWorkspacePersistenceStatus("saving_details");
    for (let attempt = 0; attempt < 40; attempt += 1) {
      await new Promise<void>((resolve) => window.setTimeout(resolve, 1500));
      if (!isCurrent()) return;
      try {
        const job = await getPostSaveJobStatus(sttmId, jobId);
        if (!isCurrent()) return;
        if (job.status === "completed") {
          activePostSaveJobRef.current = null;
          setWorkspacePersistenceStatus("saved");
          return;
        }
        if (job.status === "failed") {
          activePostSaveJobRef.current = null;
          setWorkspacePersistenceStatus("error");
          setWorkspacePersistenceError("Draft saved, but its background details need retry.");
          return;
        }
      } catch { /* A transient status-read failure does not undo a committed draft. */ }
    }
    if (isCurrent()) {
      activePostSaveJobRef.current = null;
      setWorkspacePersistenceStatus("details_pending");
    }
  }, []);

  const enqueueBackendAutosave = useCallback((
    sttmId: string,
    payload: Parameters<typeof autosaveSttm>[1],
    signature: string,
  ) => {
    // Repeated visibility/explicit flushes of the same pending revision are
    // observers, not new edits. Failed saves remain explicitly retryable.
    const queued = pendingBackendAutosaveRef.current ?? backendAutosaveActiveRef.current;
    if (backendAutosaveInFlightRef.current && queued?.sttmId === sttmId && queued.signature === signature) return queued.revision;
    // Coalesce rapid UI mutations while preserving write order. Without this,
    // a slower pre-join save can finish after the join save and erase the
    // newest relation graph from the durable snapshot.
    const revision = ++persistenceRevisionRef.current;
    activePostSaveJobRef.current = null;
    backendAutosaveErrorRef.current = null;
    pendingBackendAutosaveRef.current = { sttmId, payload, signature, revision };
    setWorkspacePersistenceStatus("saving");
    setWorkspacePersistenceError(null);
    if (backendAutosaveInFlightRef.current) return revision;
    backendAutosaveInFlightRef.current = true;
    backendAutosavePromiseRef.current = (async () => {
      while (pendingBackendAutosaveRef.current) {
        const pending = pendingBackendAutosaveRef.current;
        pendingBackendAutosaveRef.current = null;
        backendAutosaveActiveRef.current = pending;
        try {
          const result = await autosaveSttm(pending.sttmId, pending.payload);
          lastBackendAutosaveSignatureRef.current = pending.signature;
          lastBackendAutosaveAcknowledgementRef.current = {
            sttmId: pending.sttmId, signature: pending.signature, revision: pending.revision,
          };
          if (!pendingBackendAutosaveRef.current && pending.revision === persistenceRevisionRef.current) {
            if (result.post_save_job_id && result.post_save_job_status !== "completed") {
              void trackPostSaveJob(pending.sttmId, result.post_save_job_id, pending.revision);
            } else {
              setWorkspacePersistenceStatus("saved");
            }
          }
        } catch (error) {
          // A newer coalesced snapshot supersedes the failed request. Never
          // replace it with stale data or run the two writes concurrently.
          if (pendingBackendAutosaveRef.current) continue;
          pendingBackendAutosaveRef.current = pending;
          backendAutosaveErrorRef.current = error instanceof Error
            ? error : new Error("Unable to save the draft workspace.");
          setWorkspacePersistenceStatus("error");
          setWorkspacePersistenceError(
            error instanceof Error ? error.message : "Unable to save the draft workspace.",
          );
          console.warn("Unable to autosave the active STTM workspace.", error);
          break;
        }
      }
    })().finally(() => {
      backendAutosaveActiveRef.current = null;
      backendAutosaveInFlightRef.current = false;
      backendAutosavePromiseRef.current = null;
    });
    return revision;
  }, [trackPostSaveJob]);

  const currentAssistantPage = useMemo(
    () => getSttmBuilderAssistantPage(pathname),
    [pathname],
  );

  const currentAssistantSurface = currentAssistantPage === "mapping" ? "MAPPING" : "SOURCE_SELECTION";

  const isInSttmBuilder = pathname.startsWith("/sttm");
  const isNewSession = pathname === "/sttm/builder/new";

  // Backend-first hydration. The generic ::new cache is read only for a truly
  // new draft. Mapping/summary refreshes recover identity from a tiny pointer
  // and then reload the latest backend snapshot.
  useEffect(() => {
    let cancelled = false;
    const hydrateSession = async () => {
      if (!isInSttmBuilder) {
        setSessionHydrated(true);
        return;
      }
      // Moving between Selection/Mapping/Summary of the active workspace is
      // navigation, not a reopen. Preserve edits and loaded column contracts.
      const routeId = pathname.match(/^\/sttm\/builder\/([^/]+)/)?.[1];
      const workspace = store.getState().sttmBuilder;
      const hasWorkspace = Boolean(workspace.activeSttmId || workspace.mappings.length
        || workspace.sourceAttributeGroups.length || workspace.targetAttributeGroup);
      if (getAuthenticatedReadScope() && hasWorkspace && !hasExplicitNewDraftIntent()
          && (!state.activeSttmId || state.openSttmStatus === "success")
          && (!routeId || routeId === "new" || routeId === state.activeSttmId)) {
        setSessionHydrated(true);
        void authService.getSession().catch(() => {}); // May revalidate in the background.
        return;
      }
      setSessionHydrated(false);
      let userId: string | null = null;
      try {
        const session = await authService.getSession();
        userId = session?.user_id != null ? String(session.user_id) : null;
      } catch {
        // Authentication errors are handled by the normal database bootstrap.
      }
      if (cancelled) return;
      const durableRouteId = pathname.match(/^\/sttm\/builder\/([^/]+)/)?.[1];
      if (durableRouteId && durableRouteId !== "new") {
        // SavedSttmLoader owns ID-route hydration. Keeping one owner avoids a
        // second dispatch from the global pointer recovery path.
        setSessionHydrated(true);
        return;
      }
      // Uploads navigate directly to /sttm/builder/new/mapping. Consume the
      // explicit-new marker anywhere under the new-builder route so an old
      // backend workspace pointer cannot hydrate over the uploaded preview.
      const explicitNewDraft =
        pathname.startsWith("/sttm/builder/new") &&
        consumeExplicitNewDraftIntent();
      if (explicitNewDraft) {
        window.localStorage.removeItem(getActiveWorkspacePointerKey(userId));
      }

      // A saved mapping can navigate back to Selection at the same /new route.
      // Preserve that backend identity rather than treating it as a new draft.
      if (state.activeProjectId && state.activeSttmId) {
        if (state.openSttmStatus === "success") {
          setSessionHydrated(true);
          return;
        }
        if (state.openSttmStatus === "loading") return;

        const hydrationKey = `${pathname}:${state.activeProjectId}:${state.activeSttmId}`;
        if (backendHydrationAttemptRef.current !== hydrationKey) {
          backendHydrationAttemptRef.current = hydrationKey;
          try {
            await dispatch(openSttmFromBackend({
              projectId: String(state.activeProjectId),
              sttmId: String(state.activeSttmId),
            })).unwrap();
          } catch (error) {
            console.warn("Unable to refresh the saved STTM workspace.", error);
          }
        }
        if (!cancelled) setSessionHydrated(true);
        return;
      }
      if (state.openSttmStatus === "loading") {
        return;
      }

      if (!explicitNewDraft) {
        try {
          const rawPointer = window.localStorage.getItem(getActiveWorkspacePointerKey(userId));
          const pointer = rawPointer
            ? JSON.parse(rawPointer) as { projectId?: string; sttmId?: string }
            : null;
          if (pointer?.projectId && pointer?.sttmId) {
            const hydrationKey = `${pathname}:${pointer.projectId}:${pointer.sttmId}`;
            backendHydrationAttemptRef.current = hydrationKey;
            await dispatch(openSttmFromBackend({
              projectId: String(pointer.projectId),
              sttmId: String(pointer.sttmId),
            })).unwrap();
            if (!cancelled) setSessionHydrated(true);
            return;
          }
        } catch (error) {
          console.warn("Unable to resume the saved STTM workspace.", error);
        }
      }

      if (isNewSession || explicitNewDraft) {
        try {
          const newSessionKey = getScopedStorageKey(userId, null, null);
          const rawSession = window.localStorage.getItem(newSessionKey);
          if (rawSession) {
            const parsedSession = JSON.parse(rawSession) as PersistedSttmBuilderSession;
            if (!parsedSession.activeProjectId && !parsedSession.activeSttmId) {
              dispatch(hydrateBuilderSession(parsedSession));
            }
          }
        } catch (error) {
          console.warn("Unable to restore the new STTM draft session.", error);
        }
        if (!cancelled) setSessionHydrated(true);
        return;
      }

      if (!cancelled) setSessionHydrated(true);
    };

    void hydrateSession();
    return () => {
      cancelled = true;
    };
  }, [
    dispatch,
    isInSttmBuilder,
    isNewSession,
    pathname,
    store,
    state.activeProjectId,
    state.activeSttmId,
    state.openSttmStatus,
  ]);

  // Parallel data fetching - dispatch both thunks simultaneously
  // Loaded metadata is retained for the verified session; relevant edits and
  // explicit refresh invalidate it. Step navigation must not reload catalogs.
  useEffect(() => {
    if (!sessionHydrated || !isInSttmBuilder) {
      return;
    }
    // Dispatch both in parallel - thunks will self-skip if cache is fresh
    void Promise.all([
      dispatch(fetchDatabases()),
      dispatch(fetchDerivedSources()),
    ]);
  }, [dispatch, sessionHydrated, isInSttmBuilder, state.activeProjectId]);

  const selectedCountSignature = JSON.stringify([
    state.activeSttmId,
    [...state.sources, ...state.targets].filter(table => table.isSelected).map(table => table.qualifiedName).sort(),
  ]);
  useEffect(() => {
    if (!sessionHydrated || !isInSttmBuilder || state.openSttmStatus === 'loading') return;
    const [, names] = JSON.parse(selectedCountSignature) as [string | null, string[]];
    if (names.length) void dispatch(fetchSelectedTableCounts(names));
  }, [dispatch, selectedCountSignature, sessionHydrated, isInSttmBuilder, state.openSttmStatus]);

  // Backend snapshots persist selected table/column contracts, but not the
  // transient Redux attribute groups used by Selection and Derived Source UI.
  // Rehydrate only the missing groups when a saved mapping is reopened so a
  // 20+ table workspace does not render every selected relation as "0 cols".
  useEffect(() => {
    if (!sessionHydrated || !isInSttmBuilder || state.openSttmStatus === "loading") {
      return;
    }

    const selectedSourceNames = resolveSelectedSourceTables(state).map(
      (table) => table.qualifiedName,
    );
    const loadedSourceNames = new Set(
      state.sourceAttributeGroups
        .filter((group) => group.columns.length > 0)
        .map((group) => group.qualifiedName),
    );
    const missingSourceNames = selectedSourceNames.filter(
      (qualifiedName) =>
        !loadedSourceNames.has(qualifiedName)
        && !state.attributeErrors?.[qualifiedName]
        && !sourceAttributesInFlightRef.current.has(qualifiedName),
    );
    const selectedTarget = resolveSelectedTargetTable(state);
    const targetLoaded = Boolean(
      selectedTarget
      && state.targetAttributeGroup?.qualifiedName === selectedTarget.qualifiedName
      && state.targetAttributeGroup.columns.length > 0,
    );
    const missingTargetNames = selectedTarget && !state.attributeErrors?.[selectedTarget.qualifiedName] && !targetLoaded
      && !targetAttributesInFlightRef.current.has(selectedTarget.qualifiedName)
      ? [selectedTarget.qualifiedName]
      : [];

    const selectedDerivedSources = state.derivedSources.filter((source) => source.isSelected);
    const relationshipSourceCount = selectedSourceNames.length + selectedDerivedSources.length;
    const relationshipSignature = JSON.stringify([
      state.activeSttmId ?? null,
      state.activeProjectId ?? null,
      [...selectedSourceNames].sort(),
      selectedDerivedSources.map((source) => [source.id, source.sqlText]).sort(),
    ]);
    const attributesComplete = !missingSourceNames.length && !missingTargetNames.length;
    const relationshipsComplete =
      relationshipSourceCount < 2
      || relationshipHydrationSignatureRef.current === relationshipSignature;

    if (attributesComplete && relationshipsComplete) {
      attributeHydrationSignatureRef.current = null;
      return;
    }

    const signature = JSON.stringify({
      source: [...missingSourceNames].sort(),
      target: missingTargetNames,
    });
    if (
      attributeHydrationSignatureRef.current === signature
      && relationshipsComplete
    ) {
      return;
    }
    attributeHydrationSignatureRef.current = signature;
    if (selectionMetadataTimerRef.current !== null) {
      window.clearTimeout(selectionMetadataTimerRef.current);
    }
    selectionMetadataTimerRef.current = window.setTimeout(() => {
      selectionMetadataTimerRef.current = null;
      const requests: Promise<unknown>[] = [];
      if (missingSourceNames.length) {
        missingSourceNames.forEach((name) => sourceAttributesInFlightRef.current.add(name));
        requests.push(dispatch(
          fetchAttributes({ qualifiedNames: missingSourceNames, side: "source" }),
        ).finally(() => {
          missingSourceNames.forEach((name) => sourceAttributesInFlightRef.current.delete(name));
        }));
      }
      if (missingTargetNames.length) {
        missingTargetNames.forEach((name) => targetAttributesInFlightRef.current.add(name));
        requests.push(dispatch(
          fetchAttributes({ qualifiedNames: missingTargetNames, side: "target" }),
        ).finally(() => {
          missingTargetNames.forEach((name) => targetAttributesInFlightRef.current.delete(name));
        }));
      }
      if (relationshipSourceCount >= 2 && !relationshipsComplete) {
        relationshipHydrationSignatureRef.current = relationshipSignature;
        requests.push(dispatch(fetchRelationships()));
      }
      void Promise.all(requests).finally(() => {
        attributeHydrationSignatureRef.current = null;
      });
    }, SELECTION_METADATA_DEBOUNCE_MS);

    return () => {
      if (selectionMetadataTimerRef.current !== null) {
        window.clearTimeout(selectionMetadataTimerRef.current);
        selectionMetadataTimerRef.current = null;
        // A cancelled debounce did not fetch this signature. Do not let the
        // next render mistake it for an in-flight/completed hydration request.
        attributeHydrationSignatureRef.current = null;
      }
    };
  }, [
    dispatch,
    isInSttmBuilder,
    sessionHydrated,
    state.activeSttmId,
    state.activeProjectId,
    state.derivedSources,
    state.openSttmStatus,
    state.sourceAttributeGroups,
    state.sourceDatabases,
    state.sources,
    state.targetAttributeGroup,
    state.targetDatabases,
    state.targets,
  ]);

  // Re-entering the builder checks pipeline-published versions once, even if the
  // selection is unchanged. No polling or active-job evidence refresh is needed.
  useEffect(() => {
    if (!isInSttmBuilder) lastPreparedContextSignatureRef.current = null;
  }, [isInSttmBuilder]);

  // Prepare one immutable semantic/FIR/precedent handle after the exact
  // workspace selection settles. Full YAML and FIR evidence stay server-side.
  useEffect(() => {
    if (
      !sessionHydrated
      || !isInSttmBuilder
      || state.openSttmStatus === "loading"
      || state.loadState.attributes === "loading"
      || state.loadState.relationships === "loading"
    ) {
      return;
    }
    const selectedSourceTables = resolveSelectedSourceTables(state);
    const selectedDerivedSources = state.derivedSources
      .filter((source) => source.isSelected)
      .map((source) => source.id);
    if (!selectedSourceTables.length && !selectedDerivedSources.length) return;
    const rawWorkspace = snapshotFromState(state, "assistant.requested", {
      page: state.targetAttributeGroup ? "mapping" : "builder",
      surface: state.targetAttributeGroup ? "MAPPING" : "SOURCE_SELECTION",
    }) as unknown as Record<string, unknown>;
    const {
      workspace,
      dependencyHash: snapshotHash,
    } = preparedWorkspaceSnapshot(rawWorkspace);
    if (!snapshotHash) return;
    const payload = {
      workspace,
      workspace_context_id: state.workspaceContextId,
      workspace_context_hash: state.workspaceContextHash,
      semantic_bundle_id: state.semanticBundleId,
      semantic_bundle_hash: state.semanticBundleHash,
      learning_context_id: state.learningContextId,
      learning_context_hash: state.learningContextHash,
      force: false,
    };
    const signature = snapshotHash;
    if (
      lastPreparedContextSignatureRef.current === signature
      || preparedContextInFlightSignatureRef.current === signature
    ) {
      return;
    }
    dispatch(markPreparedWorkspaceContextUpdating({ snapshotHash }));
    if (semanticPrefetchTimerRef.current !== null) {
      window.clearTimeout(semanticPrefetchTimerRef.current);
    }
    semanticPrefetchTimerRef.current = window.setTimeout(() => {
      semanticPrefetchTimerRef.current = null;
      preparedContextInFlightSignatureRef.current = signature;
      void preparedContextService.prepare(payload)
        .then((prepared) => {
          dispatch(applyPreparedWorkspaceContext({
            context: prepared,
            snapshotHash,
          }));
          lastPreparedContextSignatureRef.current = signature;
          const compact = {
            workspace_context_id: prepared.workspace_context_id,
            workspace_context_hash: prepared.workspace_context_hash,
            semantic_bundle_id: prepared.semantic_bundle_id ?? null,
            semantic_bundle_hash: prepared.semantic_bundle_hash ?? null,
            learning_context_id: prepared.learning_context_id ?? null,
            learning_context_hash: prepared.learning_context_hash ?? null,
            snapshot_hash: snapshotHash,
            status: prepared.status,
          };
          window.sessionStorage.setItem(
            PREPARED_CONTEXT_SESSION_KEY,
            JSON.stringify(compact),
          );
          if (typeof BroadcastChannel !== "undefined") {
            const channel = new BroadcastChannel(PREPARED_CONTEXT_CHANNEL);
            channel.postMessage(compact);
            channel.close();
          }
        })
        .catch((error) => {
          const message =
            error instanceof Error ? error.message : "AI context preparation failed.";
          dispatch(failPreparedWorkspaceContext({ snapshotHash, error: message }));
          console.warn("Prepared workspace context did not complete.", error);
        })
        .finally(() => {
          if (preparedContextInFlightSignatureRef.current === signature) {
            preparedContextInFlightSignatureRef.current = null;
          }
        });
    }, PREPARED_CONTEXT_DEBOUNCE_MS);
    return () => {
      if (semanticPrefetchTimerRef.current !== null) {
        window.clearTimeout(semanticPrefetchTimerRef.current);
        semanticPrefetchTimerRef.current = null;
      }
    };
  }, [
    dispatch,
    isInSttmBuilder,
    sessionHydrated,
    state.derivedSources,
    state.loadState.attributes,
    state.loadState.relationships,
    state.openSttmStatus,
    state.relationships,
    state.mappingIntent,
    state.mappings,
    state.selectedMappingIds,
    state.drivingTableId,
    state.semanticBundleId,
    state.semanticBundleHash,
    state.learningContextId,
    state.learningContextHash,
    state.workspaceContextId,
    state.workspaceContextHash,
    state.sourceDatabases,
    state.sources,
    state.targetDatabases,
    state.targets,
    state.activeProjectId,
    state.activeSttmId,
    state.sourceAttributeGroups,
    state.sourceFilterSql,
    state.sourceFilterGroups,
    state.sourceQuerySql,
    state.sourceGroupBySql,
    state.sourceOrderBySql,
    state.sourceQueryModifiers,
    state.mappingSql,
    state.compiledMappingSql,
  ]);

  const persistedBuilderSession = useMemo<PersistedSttmBuilderSession>(() => persistedWorkspaceSession(state), [state]);
  const latestStateRef = useRef(state);
  const latestPersistedSessionRef = useRef(persistedBuilderSession);
  const latestAssistantPageRef = useRef(currentAssistantPage);
  const latestAssistantSurfaceRef = useRef(currentAssistantSurface);
  const latestCriticalSignatureRef = useRef("");
  latestStateRef.current = state;
  latestPersistedSessionRef.current = persistedBuilderSession;
  latestAssistantPageRef.current = currentAssistantPage;
  latestAssistantSurfaceRef.current = currentAssistantSurface;

  // Only durable user-authored semantics make a backend draft dirty. Catalog
  // hydration, recommendation refreshes, and cache timestamps stay browser-only.
  const criticalStateSignature = useMemo(
    () => criticalWorkspaceFingerprint(state),
    [state],
  );
  latestCriticalSignatureRef.current = criticalStateSignature;

  useEffect(() => {
    // One baseline per open request: reopening the same snapshot recaptures
    // it, while autosaves inside one open never reset it (which would silently
    // swallow edits made while a save was in flight).
    if (state.openSttmStatus === "loading") {
      backendBaselineIdentityRef.current = null;
      return;
    }
    const identity = state.activeSttmId
      ? `${state.activeProjectId}:${state.activeSttmId}`
      : null;
    if (
      sessionHydrated
      && identity
      && state.openSttmStatus === "success"
      && state.loadState.attributes !== "loading"
      && backendBaselineIdentityRef.current !== identity
    ) {
      backendBaselineIdentityRef.current = identity;
      lastBackendAutosaveSignatureRef.current = criticalStateSignature;
    }
  }, [
    criticalStateSignature,
    sessionHydrated,
    state.activeSnapshotId,
    state.activeSttmId,
    state.loadState.attributes,
    state.openSttmRequestId,
    state.openSttmStatus,
  ]);

  const nonCriticalStateSignature = useMemo(() => {
    return JSON.stringify({
      chatMessages: state.chatMessages,
      assistantSignals: state.assistantSignals,
      assistantInferences: state.assistantInferences,
      assistantUnreadCount: state.assistantUnreadCount,
      semanticBundleId: state.semanticBundleId,
      semanticBundleLabel: state.semanticBundleLabel,
      semanticLevel: state.semanticLevel,
      semanticStatus: state.semanticStatus,
      semanticViewName: state.semanticViewName,
      semanticContextSummary: state.semanticContextSummary,
      semanticContextItems: state.semanticContextItems,
      semanticLineage: state.semanticLineage,
      semanticDatahubContext: state.semanticDatahubContext,
      datahubStatus: state.datahubStatus,
    });
  }, [
    state.chatMessages,
    state.assistantSignals,
    state.assistantInferences,
    state.assistantUnreadCount,
    state.semanticBundleId,
    state.semanticBundleLabel,
    state.semanticLevel,
    state.semanticStatus,
    state.semanticViewName,
    state.semanticContextSummary,
    state.semanticContextItems,
    state.semanticLineage,
    state.semanticDatahubContext,
    state.datahubStatus,
  ]);

  // Persist full state to localStorage with scoped key
  const persistState = useCallback((persistBackend = false, requireAcknowledgement = false) => {
    try {
      const latestState = latestStateRef.current;
      const storageKey = getScopedStorageKey(
        latestState.session?.user_id != null ? String(latestState.session.user_id) : null,
        latestState.activeProjectId,
        latestState.activeSttmId,
        latestState.activeSnapshotId,
      );
      persistBrowserWorkspace(storageKey, latestPersistedSessionRef.current);
      if (latestState.activeProjectId && latestState.activeSttmId) {
        window.localStorage.setItem(
          getActiveWorkspacePointerKey(
            latestState.session?.user_id != null ? String(latestState.session.user_id) : null,
          ),
          JSON.stringify({
            projectId: latestState.activeProjectId,
            sttmId: latestState.activeSttmId,
            snapshotId: latestState.activeSnapshotId,
          }),
        );
        if (
          persistBackend
          && (latestCriticalSignatureRef.current !== lastBackendAutosaveSignatureRef.current
            || pendingBackendAutosaveRef.current !== null
            || backendAutosaveInFlightRef.current)
        ) {
          const signature = latestCriticalSignatureRef.current;
          const workspaceSnapshot = snapshotFromState(durableWorkspaceState(latestState), "workspace.autosaved", {
            page: latestAssistantPageRef.current,
            surface: latestAssistantSurfaceRef.current,
            milestone: "workspace.autosaved",
          });
          const revision = enqueueBackendAutosave(latestState.activeSttmId, {
            workspace_snapshot: workspaceSnapshot as unknown as Record<string, unknown>,
            action: "workspace.autosaved",
            session_id: latestState.session?.user_id != null ? String(latestState.session.user_id) : null,
            thread_id: latestState.agentThreadId,
            semantic_bundle_id: latestState.semanticBundleId,
            semantic_bundle_hash:
              typeof latestState.semanticContextSummary?.bundle_hash === "string"
                ? latestState.semanticContextSummary.bundle_hash
                : null,
          }, signature);
          return { sttmId: latestState.activeSttmId, signature, revision };
        }
      }
    } catch (error) {
      console.warn("Unable to persist STTM builder draft session.", error);
      if (requireAcknowledgement) throw error;
    }
  }, [enqueueBackendAutosave]);

  const flushWorkspace = useCallback(async () => {
    // Dispatch commits synchronously; React may not have rendered it yet. All
    // persistence refs must describe that same state, without committing edits.
    const currentState = store.getState().sttmBuilder;
    const currentSession = persistedWorkspaceSession(currentState);
    const currentSignature = criticalWorkspaceFingerprint(currentState);
    latestStateRef.current = currentState;
    latestPersistedSessionRef.current = currentSession;
    latestCriticalSignatureRef.current = currentSignature;
    const requested = persistState(true, true);
    while (
      pendingBackendAutosaveRef.current
      || backendAutosaveInFlightRef.current
    ) {
      const request = backendAutosavePromiseRef.current;
      if (!request) {
        throw backendAutosaveErrorRef.current ?? new Error("The draft save needs retry.");
      }
      await request;
      if (backendAutosaveErrorRef.current) throw backendAutosaveErrorRef.current;
    }
    if (requested) {
      const acknowledged = lastBackendAutosaveAcknowledgementRef.current;
      if (!acknowledged || acknowledged.sttmId !== requested.sttmId
        || acknowledged.signature !== requested.signature || acknowledged.revision < requested.revision) {
        throw new Error("The requested draft revision was superseded. Please save again.");
      }
    }
  }, [persistState, store]);

  const getWorkspaceSnapshot = useCallback(() => (
    snapshotFromState(latestStateRef.current, "recommendation.preview", {
      page: latestAssistantPageRef.current,
      surface: latestAssistantSurfaceRef.current,
      milestone: "mapping",
    }) as unknown as Record<string, unknown>
  ), []);

  const previousWorkflowPathRef = useRef(pathname);
  useEffect(() => {
    if (
      previousWorkflowPathRef.current !== pathname
      && sessionHydrated
      && isInSttmBuilder
    ) {
      // Route changes cancel debounce timers, so capture the newest state
      // before the old workflow stage unmounts.
      persistState(true);
    }
    previousWorkflowPathRef.current = pathname;
  }, [isInSttmBuilder, pathname, persistState, sessionHydrated]);

  useEffect(() => {
    if (!sessionHydrated || !isInSttmBuilder) return;
    const flushHiddenWorkspace = () => {
      if (document.visibilityState === "hidden") {
        persistState(true);
      }
    };
    const flushPage = () => persistState(true);
    document.addEventListener("visibilitychange", flushHiddenWorkspace);
    window.addEventListener("pagehide", flushPage);
    return () => {
      document.removeEventListener("visibilitychange", flushHiddenWorkspace);
      window.removeEventListener("pagehide", flushPage);
    };
  }, [isInSttmBuilder, persistState, sessionHydrated]);

  useEffect(() => {
    if (!sessionHydrated || !isInSttmBuilder) return;
    const flushForExplicitAction = () => {
      void flushWorkspace().catch((error) => {
        console.warn("Unable to flush the draft workspace.", error);
      });
    };
    const events = [
      "sttm:explicit-save",
      "sttm:run-validation",
      "sttm:before-publish",
    ];
    const flushForRequestedSave = (event: Event) => {
      const detail = (event as CustomEvent<{ acknowledged?: boolean; done?: () => void }>).detail;
      if (detail) {
        detail.acknowledged = true;
      }
      void flushWorkspace()
        .catch((error) => {
          console.warn("Unable to flush the draft workspace.", error);
        })
        .finally(() => {
          detail?.done?.();
        });
    };
    events.forEach((event) => window.addEventListener(event, flushForExplicitAction));
    window.addEventListener("sttm:flush-workspace", flushForRequestedSave);
    return () => {
      events.forEach((event) => window.removeEventListener(event, flushForExplicitAction));
      window.removeEventListener("sttm:flush-workspace", flushForRequestedSave);
    };
  }, [flushWorkspace, isInSttmBuilder, sessionHydrated]);

  const dirtySinceRef = useRef<number | null>(null);
  const dirtyWorkspaceRef = useRef<string | null>(null);
  // Coalesced draft persistence with a maximum continuous-edit wait.
  useEffect(() => {
    if (!sessionHydrated || !isInSttmBuilder || state.openSttmStatus === "loading") {
      return;
    }
    const workspaceIdentity = `${state.activeProjectId}:${state.activeSttmId}`;
    if (dirtyWorkspaceRef.current !== workspaceIdentity) {
      dirtyWorkspaceRef.current = workspaceIdentity;
      dirtySinceRef.current = null;
    }
    if (criticalStateSignature === lastBackendAutosaveSignatureRef.current) {
      dirtySinceRef.current = null;
      return;
    }
    // Only a backend-acknowledged signature is clean. Effect cleanup can cancel
    // scheduled work, so scheduling must not consume its dirty signature.
    if (criticalPersistTimerRef.current !== null) {
      window.clearTimeout(criticalPersistTimerRef.current);
    }
    dirtySinceRef.current ??= Date.now();
    const remaining = Math.max(0, CRITICAL_STATE_MAX_WAIT_MS - (Date.now() - dirtySinceRef.current));
    criticalPersistTimerRef.current = window.setTimeout(() => {
      persistState(true);
      dirtySinceRef.current = null;
      criticalPersistTimerRef.current = null;
    }, Math.min(CRITICAL_STATE_DEBOUNCE_MS, remaining));

    return () => {
      if (criticalPersistTimerRef.current !== null) {
        window.clearTimeout(criticalPersistTimerRef.current);
        criticalPersistTimerRef.current = null;
      }
    };
  }, [criticalStateSignature, sessionHydrated, persistState, isInSttmBuilder, state.openSttmStatus,
    state.activeProjectId, state.activeSttmId]);

  // Non-critical state persistence (5s debounce)
  useEffect(() => {
    if (!sessionHydrated || !isInSttmBuilder || state.openSttmStatus === "loading") {
      return;
    }
    // Skip if signature hasn't changed
    if (nonCriticalStateSignature === lastNonCriticalStateSignatureRef.current) {
      return;
    }
    lastNonCriticalStateSignatureRef.current = nonCriticalStateSignature;

    if (nonCriticalPersistTimerRef.current !== null) {
      window.clearTimeout(nonCriticalPersistTimerRef.current);
    }
    nonCriticalPersistTimerRef.current = window.setTimeout(() => {
      persistState(false);
      nonCriticalPersistTimerRef.current = null;
    }, NON_CRITICAL_STATE_DEBOUNCE_MS);

    return () => {
      if (nonCriticalPersistTimerRef.current !== null) {
        window.clearTimeout(nonCriticalPersistTimerRef.current);
        nonCriticalPersistTimerRef.current = null;
      }
    };
  }, [nonCriticalStateSignature, sessionHydrated, persistState, isInSttmBuilder, state.openSttmStatus]);

  const assistantSignalSignature = useMemo(() => {
    const selectedSources = resolveSelectedSourceTables(state)
      .map((table) => table.qualifiedName)
      .sort();
    const selectedDerived = state.derivedSources
      .filter((source) => source.isSelected)
      .map((source) => source.id)
      .sort();
    const selectedTarget = resolveSelectedTargetTable(state)?.qualifiedName ?? null;
    const relationshipSignature = state.relationships
      .map((join) =>
        [
          join.leftTableId ?? "",
          join.rightTableId ?? "",
          join.joinType ?? "INNER",
          (join.conditions ?? [])
            .map((condition, index) => {
              const text = `${condition.leftColumn ?? ""}${condition.operator ?? "="}${condition.rightColumn ?? ""}`;
              return index > 0 && String(condition.connector ?? "").toUpperCase() === "OR" ? `${text}|OR` : text;
            })
            .join("&"),
        ].join("|"),
      )
      .sort();

    return JSON.stringify({
      page: currentAssistantPage,
      surface: currentAssistantSurface,
      selectedSources,
      selectedDerived,
      selectedTarget,
      drivingTableId: state.drivingTableId,
      relationshipSignature,
      selectedMappingCount: state.selectedMappingIds.length,
    });
  }, [
    state.sources,
    state.derivedSources,
    state.targets,
    state.drivingTableId,
    state.relationships,
    state.selectedMappingIds,
    currentAssistantPage,
    currentAssistantSurface,
  ]);

  const buildAssistantActivityType = (previousSignature: string | null) => {
    type SignalSnapshot = {
      selectedSources?: string[];
      selectedDerived?: string[];
      selectedTarget?: string | null;
      relationshipSignature?: string[];
      selectedMappingCount?: number;
    };
    const parseSnapshot = (signature: string | null): SignalSnapshot | null => {
      if (!signature) return null;
      try {
        return JSON.parse(signature) as SignalSnapshot;
      } catch {
        return null;
      }
    };
    const current = parseSnapshot(assistantSignalSignature);
    const previous = parseSnapshot(previousSignature);
    const changed = (left: unknown, right: unknown) => JSON.stringify(left ?? null) !== JSON.stringify(right ?? null);

    // Relationships can be inferred automatically as tables are selected. Classify
    // the user action that actually changed instead of treating any existing join
    // as a new join checkpoint forever.
    if (current && previous) {
      if (changed(current.selectedSources, previous.selectedSources)) {
        return (current.selectedSources?.length ?? 0) > 1 ? "source_set_completed" : "selection_changed";
      }
      if (current.selectedTarget !== previous.selectedTarget) {
        return current.selectedTarget ? "target_selected" : "selection_changed";
      }
      if (changed(current.selectedDerived, previous.selectedDerived)) {
        return (current.selectedDerived?.length ?? 0) > 0 ? "derived_source_selected" : "selection_changed";
      }
      if (changed(current.relationshipSignature, previous.relationshipSignature)) {
        return "join_completed";
      }
      if (current.selectedMappingCount !== previous.selectedMappingCount) {
        return "mapping_context_changed";
      }
    }

    if ((current?.selectedSources?.length ?? 0) > 1) return "source_set_completed";
    if (current?.selectedTarget) return "target_selected";
    if ((current?.selectedDerived?.length ?? 0) > 0) return "derived_source_selected";
    if ((current?.relationshipSignature?.length ?? 0) > 0) return "join_completed";
    return currentAssistantPage === "mapping" ? "mapping_context_changed" : "selection_changed";
  };

  const runAssistantSignalEvaluation = (signature: string, activityType: string) => {
    signalEvaluationInFlightRef.current = true;
    dispatch(clearAssistantSignalsForContext());
    void dispatch(
      evaluateFirRecommendations({
        checkpoint: activityType,
        page: currentAssistantPage,
        surface: currentAssistantSurface,
        scopeType:
          activityType === "target_selected"
            ? "target"
            : activityType.includes("derived_source")
              ? "derived_source"
              : currentAssistantPage === "mapping"
                ? "mapping"
                : "table_set",
        candidateAction: activityType,
      }),
    ).finally(() => {
      signalEvaluationInFlightRef.current = false;
      const queuedEvaluation = queuedAssistantSignalEvaluationRef.current;
      if (!queuedEvaluation || queuedEvaluation.signature === signature) {
        queuedAssistantSignalEvaluationRef.current = null;
        return;
      }
      queuedAssistantSignalEvaluationRef.current = null;
      lastAssistantSignalSignature.current = queuedEvaluation.signature;
      runAssistantSignalEvaluation(queuedEvaluation.signature, queuedEvaluation.activityType);
    });
  };

  useEffect(() => {
    if (
      !sessionHydrated ||
      !isInSttmBuilder ||
      state.openSttmStatus === "loading" ||
      (currentAssistantPage === "mapping" && (!state.activeProjectId || !state.activeSttmId))
    ) {
      abortPendingEvaluateSignals();
      dispatch(clearAssistantSignalsForContext());
      return;
    }
    if (!state.loadState.initial || state.loadState.initial === "loading") {
      return;
    }
    // Source selection starts relationship discovery asynchronously. Evaluate
    // after it settles so one user action produces one complete checkpoint.
    if (state.loadState.relationships === "loading") {
      return;
    }
    if (!state.assistantPreferences.feedback_enabled && !state.assistantPreferences.recommendations_enabled) {
      return;
    }
    const hasSignalContext =
      state.sources.some((table) => table.isSelected) ||
      state.derivedSources.some((source) => source.isSelected) ||
      state.relationships.length > 0 ||
      !!state.targets.find((table) => table.isSelected) ||
      !!state.targetAttributeGroup ||
      state.selectedMappingIds.length > 0 ||
      state.mappings.length > 0;
    if (!hasSignalContext) {
      if (signalEvaluationTimerRef.current !== null) {
        window.clearTimeout(signalEvaluationTimerRef.current);
        signalEvaluationTimerRef.current = null;
      }
      queuedAssistantSignalEvaluationRef.current = null;
      abortPendingEvaluateSignals();
      lastAssistantSignalSignature.current = assistantSignalSignature;
      dispatch(clearAssistantSignalsForContext());
      return;
    }
    const previousSignature = lastAssistantSignalSignature.current;
    if (assistantSignalSignature === previousSignature) {
      return;
    }
    const activityType = buildAssistantActivityType(previousSignature);
    lastAssistantSignalSignature.current = assistantSignalSignature;
    if (signalEvaluationTimerRef.current !== null) {
      window.clearTimeout(signalEvaluationTimerRef.current);
    }
    signalEvaluationTimerRef.current = window.setTimeout(() => {
      if (signalEvaluationInFlightRef.current) {
        abortPendingEvaluateSignals();
        dispatch(clearAssistantSignalsForContext());
        queuedAssistantSignalEvaluationRef.current = {
          signature: assistantSignalSignature,
          activityType,
        };
        signalEvaluationTimerRef.current = null;
        return;
      }
      runAssistantSignalEvaluation(assistantSignalSignature, activityType);
      signalEvaluationTimerRef.current = null;
    }, 900);
    return () => {
      if (signalEvaluationTimerRef.current !== null) {
        window.clearTimeout(signalEvaluationTimerRef.current);
        signalEvaluationTimerRef.current = null;
      }
    };
  }, [
    assistantSignalSignature,
    dispatch,
    state.assistantPreferences.feedback_enabled,
    state.assistantPreferences.recommendations_enabled,
    state.loadState.initial,
    state.loadState.relationships,
    currentAssistantPage,
    sessionHydrated,
    isInSttmBuilder,
    state.openSttmStatus,
    state.activeProjectId,
    state.activeSttmId,
  ]);

  const refreshPreparedWorkspaceContext = useCallback(async () => {
    const selectedSourceTables = resolveSelectedSourceTables(state);
    const selectedDerivedSources = state.derivedSources
      .filter((source) => source.isSelected)
      .map((source) => source.id);
    if (
      !selectedSourceTables.length
      && !selectedDerivedSources.length
      && !resolveSelectedTargetTable(state)
    ) {
      return;
    }
    const rawWorkspace = snapshotFromState(state, "assistant.requested", {
      page: state.targetAttributeGroup ? "mapping" : "builder",
      surface: state.targetAttributeGroup ? "MAPPING" : "SOURCE_SELECTION",
    }) as unknown as Record<string, unknown>;
    const {
      workspace,
      dependencyHash: snapshotHash,
    } = preparedWorkspaceSnapshot(rawWorkspace);
    if (!snapshotHash) return;

    dispatch(markPreparedWorkspaceContextUpdating({ snapshotHash }));
    preparedContextInFlightSignatureRef.current = snapshotHash;
    try {
      const prepared = await preparedContextService.prepare({
        workspace,
        workspace_context_id: state.workspaceContextId,
        workspace_context_hash: state.workspaceContextHash,
        semantic_bundle_id: state.semanticBundleId,
        semantic_bundle_hash: state.semanticBundleHash,
        learning_context_id: state.learningContextId,
        learning_context_hash: state.learningContextHash,
        force: false,
      });
      dispatch(applyPreparedWorkspaceContext({
        context: prepared,
        snapshotHash,
      }));
      lastPreparedContextSignatureRef.current = snapshotHash;
      const compact = {
        workspace_context_id: prepared.workspace_context_id,
        workspace_context_hash: prepared.workspace_context_hash,
        semantic_bundle_id: prepared.semantic_bundle_id ?? null,
        semantic_bundle_hash: prepared.semantic_bundle_hash ?? null,
        learning_context_id: prepared.learning_context_id ?? null,
        learning_context_hash: prepared.learning_context_hash ?? null,
        snapshot_hash: snapshotHash,
        status: prepared.status,
      };
      window.sessionStorage.setItem(
        PREPARED_CONTEXT_SESSION_KEY,
        JSON.stringify(compact),
      );
      if (typeof BroadcastChannel !== "undefined") {
        const channel = new BroadcastChannel(PREPARED_CONTEXT_CHANNEL);
        channel.postMessage(compact);
        channel.close();
      }
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "AI context preparation failed.";
      dispatch(failPreparedWorkspaceContext({ snapshotHash, error: message }));
      throw error;
    } finally {
      if (preparedContextInFlightSignatureRef.current === snapshotHash) {
        preparedContextInFlightSignatureRef.current = null;
      }
    }
  }, [dispatch, state]);

  const value = useMemo<ContextValue>(() => {
    // Compose fullData from the two branches in Redux
    const fullData =
      state.sourceDatabases.length || state.targetDatabases.length
        ? { sources: state.sourceDatabases, targets: state.targetDatabases }
        : null;

    // Accepted joins become learned evidence for later Add Join suggestions;
    // rejected ones lower it.
    const recordRelationshipReview = (join: JoinConfig, outcome: "accepted" | "rejected") => {
      if (!join.leftTableId || !join.rightTableId) return;
      // A derived endpoint is workspace-scoped, not a physical-table FK.
      // Its accepted graph is captured by publication, never sent to the
      // physical relationship-learning endpoint with fabricated TableRefs.
      if (join.evidence?.projection_kind === "single_table_passthrough") return;
      const tableRef = (qualifiedName: string) => {
        const parts = qualifiedName.split(".");
        return {
          database: parts.at(-3) ?? "",
          schema: parts.at(-2) ?? "",
          table: parts.at(-1) ?? qualifiedName,
        };
      };
      void dbService.recordRelationshipReview(
        {
          id: join.id ?? `${join.leftTableId}__${join.rightTableId}`,
          left_table: tableRef(join.leftTableId),
          right_table: tableRef(join.rightTableId),
          constraint_name: join.constraintName ?? null,
          join_type: join.joinType,
          source: join.source,
          locked: join.locked,
          review_required: true,
          confidence: join.confidence,
          review_reason: join.reviewReason,
          evidence: join.evidence,
          conditions: (join.conditions ?? []).map((condition) => ({
            left_column: condition.leftColumn,
            right_column: condition.rightColumn,
            operator: condition.operator,
            ...joinConnectorPayload(condition.connector),
          })),
        },
        outcome,
        {
          project_id: state.activeProjectId,
          sttm_id: state.activeSttmId,
          context_hash: state.workspaceContextHash,
        },
      ).catch((error) => console.warn(`Could not record relationship ${outcome} feedback.`, error));
    };

    return {
      sessionHydrated,
      // Tree data
      fullData,

      // Flat lists
      sources: state.sources,
      targets: state.targets,
      sourceInfo: state.sourceInfo,
      targetInfo: state.targetInfo,

      // Attributes
      sourceAttributeGroups: state.sourceAttributeGroups,
      targetAttributeGroup: state.targetAttributeGroup,

      // Mapping
      mappingSuggestions: state.mappingSuggestions,
      mappingLoading: state.mappingLoading,
      autoMapStatusMessage: state.autoMapStatusMessage,
      autoMapProcessingIds: state.autoMapProcessingIds,
      autoMapGroupingEnabled: state.autoMapGroupingEnabled,
      pendingManualEditSnapshots: state.pendingManualEditSnapshots,
      autoMapBlockedByManualEdits: state.autoMapBlockedByManualEdits,
      autoMapCompletionNotice: autoMapCompletionNotice?.sttmId === state.activeSttmId ? autoMapCompletionNotice : null,

      // Chat
      chatMessages: state.chatMessages,
      agentLogicalConversationId: state.agentLogicalConversationId,
      chatLoading: state.chatLoading,
      assistantSignals: state.assistantSignals,
      assistantInferences: state.assistantInferences,
      assistantPreferences: state.assistantPreferences,
      assistantUnreadCount: state.assistantUnreadCount,
      firRecommendations: state.firRecommendations,
      firPrimaryQuestion: state.firPrimaryQuestion,
      firRecommendationLoading: state.firRecommendationLoading,
      firRecommendationCheckpoint: state.firRecommendationCheckpoint,
      firRecommendationContextKey: state.firRecommendationContextKey,
      mappingIntent: state.mappingIntent,
      semanticBundleId: state.semanticBundleId,
      semanticBundleHash: state.semanticBundleHash,
      learningContextId: state.learningContextId,
      learningContextHash: state.learningContextHash,
      workspaceContextId: state.workspaceContextId,
      workspaceContextHash: state.workspaceContextHash,
      workspaceContextStatus: state.workspaceContextStatus,
      workspaceContextCacheStatus: state.workspaceContextCacheStatus,
      workspaceContextError: state.workspaceContextError,
      semanticBundleLabel: state.semanticBundleLabel,
      semanticLevel: state.semanticLevel,
      semanticStatus: state.semanticStatus,
      semanticViewName: state.semanticViewName,
      semanticContextSummary: state.semanticContextSummary,
      semanticContextItems: state.semanticContextItems,
      semanticLineage: state.semanticLineage,
      semanticDatahubContext: state.semanticDatahubContext,
      datahubStatus: state.datahubStatus,
      pendingDerivedSourceDraft: state.pendingDerivedSourceDraft,
      derivedSourceDraftRequested: state.derivedSourceDraftRequested,
      pendingSourceReconciliation: state.pendingSourceReconciliation,

      // Session
      session: state.session,

      // Project/Mapping identity
      activeProjectId: state.activeProjectId,
      activeSttmId: state.activeSttmId,
      activeProjectName: state.activeProjectName,
      activeSttmName: state.activeSttmName,
      activeSttmDescription: state.activeSttmDescription,
      activeSnapshotId: state.activeSnapshotId,
      workspacePersistenceStatus,
      workspacePersistenceError,
      openSttmStatus: state.openSttmStatus,
      openSttmTargetPage: state.openSttmTargetPage,
      openSttmErrorMessage: state.openSttmErrorMessage,

      // Loading / error
      loadState: state.loadState,
      errorState: state.errorState,

      // Actions — data loading
      reloadInitialData: () => {
        dispatch(fetchDatabases());
        dispatch(fetchDerivedSources());
      },

      loadSchemas: (type: SelectionSide, dbId: string) => {
        dispatch(fetchSchemas({ type, dbId }));
      },

      selectSchema: (type: SelectionSide, dbId: string, schemaId: string) => {
        void dispatch(fetchTables({ type, dbId, schemaId })).then((action) => {
          const [database, schema] = schemaId.split(":", 2);
          const branch = type === "source" ? state.sourceDatabases : state.targetDatabases;
          const currentSchema = branch
            .find((item) => item.dbId === dbId)
            ?.schemas.find((item) => item.schemaId === schemaId);
          const payload = action.payload as { tables?: TableNode[] | null } | undefined;
          const tables = payload?.tables ?? currentSchema?.tables ?? [];
          void dispatch(
            evaluateFirRecommendations({
              checkpoint: "schema_browsed",
              page: "builder",
              surface: "SOURCE_SELECTION",
              scopeType: "schema",
              candidateAction:
                type === "source" ? "select_source_table" : "select_target_table",
              browsingContext: {
                side: type,
                database,
                schema,
                visible_candidate_tables: tables.map((table) => table.qualifiedName),
              },
            }),
          );
        });
      },

      // Actions — selection
      toggleSource: (tableId: string) => {
        dispatch(toggleSourceAction({ tableId }));
      },

      selectTarget: (tableId: string) => {
        dispatch(selectTargetAction({ tableId }));
        // After selecting, refresh target attributes
        const target = state.targets.find((t) => t.tableId === tableId);
        if (target) {
          dispatch(
            fetchAttributes({ qualifiedNames: [target.qualifiedName], side: "target" })
          );
        }
      },

      selectAllSources: () => dispatch(selectAllSourcesAction()),
      clearSources: () => dispatch(clearSourcesAction()),
      clearTargets: () => dispatch(clearTargetsAction()),

      // Actions — AI
      runAutoMap: (options) => {
        if (state.autoMapBlockedByManualEdits) {
          return;
        }
        void dispatch(
          evaluateFirRecommendations({
            checkpoint: "before_auto_map",
            page: "mapping",
            surface: "MAPPING",
            scopeType: "mapping",
            candidateAction: "run_auto_map",
          }),
        );
        setAutoMapCompletionNotice(null);
        const activeRequest=dispatch(runAutoMapThunk(options));
        latestAutoMapRequestRef.current=activeRequest.requestId;
        void activeRequest.then((action) => {
          const current=store.getState().sttmBuilder;
          if(latestAutoMapRequestRef.current!==action.meta.requestId
            || current.activeProjectId!==state.activeProjectId || current.activeSttmId!==state.activeSttmId)return;
          if (runAutoMapThunk.rejected.match(action)) {
            showAutoMapCompletionNotice(
              "error",
              `Auto-Mapping failed: ${(action.payload as string | undefined) ?? "Unknown error."}`,
            );
            return;
          }
          const result = action.payload;
          // A null result means auto-map was skipped (no sources/target selected).
          if (!result) return;
          const issueCount = result.failedTargets.length;
          const { needsCheck, invalid } = result.completion as { needsCheck?: number; invalid?: number };
          // Drafts that did not pass the backend's checks are what still needs review.
          const reviewCount = needsCheck !== undefined ? needsCheck + (invalid ?? 0)
            : result.completion.newProposals + result.completion.replacementProposals;
          // Targets skipped for size were never examined; say so instead of implying no match.
          const message = autoMapCompletionMessage(result.totalCount, result.completion)
            + autoMapBudgetSkipNotice(autoMapBudgetSkippedCount(result.autoMappingReview));
          showAutoMapCompletionNotice(
            issueCount > 0 || result.completion.unresolved > 0 || reviewCount > 0 ? "warning" : "success",
            message,
            reviewCount,
          );
        }).finally(() => {
          if(latestAutoMapRequestRef.current!==activeRequest.requestId)return;
          void dispatch(
            evaluateFirRecommendations({
              checkpoint: "on_auto_map_review",
              page: "mapping",
              surface: "MAPPING",
              scopeType: "mapping",
              candidateAction: "review_auto_map",
            }),
          );
        });
      },
      dismissAutoMapCompletionNotice: () => setAutoMapCompletionNotice(null),
      sendChatMessage: (message: string) => {
        dispatch(sendChatMessageThunk(message));
      },
      setActiveProjectIdentity: ({ projectId, projectName }) => {
        dispatch(
          setActiveProjectIdentityAction({
            projectId,
            projectName: projectName ?? null,
          }),
        );
      },
      resetChatSession: () => {
        dispatch(resetChatSessionAction());
      },
      restoreChatSession: ({ messages, logicalConversationId }) => {
        dispatch(restoreChatSessionAction({ messages, logicalConversationId }));
      },
      submitChatFeedback: ({ messageId, rating, comment }) => {
        const targetMessage = state.chatMessages.find((item) => item.id === messageId);
        dispatch(
          submitChatFeedbackThunk({
            messageId,
            rating,
            comment: comment ?? null,
            requestId: targetMessage?.requestId ?? null,
            conversationId: targetMessage?.conversationId ?? state.agentThreadId,
          }),
        );
      },
      refreshAssistantSignals: (activityType?: string) => {
        const checkpoint =
          activityType ?? buildAssistantActivityType(lastAssistantSignalSignature.current);
        void dispatch(
          evaluateFirRecommendations({
            checkpoint,
            page: currentAssistantPage,
            surface: currentAssistantSurface,
            scopeType:
              checkpoint.includes("derived_source")
                ? "derived_source"
                : currentAssistantPage === "mapping"
                  ? "mapping"
                  : "table_set",
            candidateAction: checkpoint,
          }),
        );
      },
      // Compatibility action: one owner loads published semantics and FIR.
      requestSemanticRefresh: refreshPreparedWorkspaceContext,
      refreshPreparedWorkspaceContext,
      flushWorkspace,
      getWorkspaceSnapshot,
      respondToAssistantSignal: ({ signalId, status, optionSelected, rating, comment }) => {
        dispatch(
          respondToAssistantSignalThunk({
            signalId,
            status,
            optionSelected: optionSelected ?? null,
            rating: rating ?? null,
            comment: comment ?? null,
          }),
        );
      },
      updateAssistantPreferences: (settings) => {
        dispatch(updateAssistantPreferencesThunk(settings));
      },
      openPendingDerivedSourceDraft: () => {
        dispatch(openPendingDerivedSourceDraftAction());
      },
      acknowledgePendingDerivedSourceDraft: () => {
        dispatch(acknowledgePendingDerivedSourceDraftAction());
      },
      dismissPendingDerivedSourceDraft: () => {
        dispatch(dismissPendingDerivedSourceDraftAction());
      },
      acknowledgeSourceReconciliation: () => {
        dispatch(sourceReconciliationAcknowledgedAction());
      },
      applyPendingAiMappingReview: () => dispatch(acceptPendingAiMappingReviews(undefined)).unwrap(),
      skipPendingAiMappingReview: () => {
        dispatch(skipPendingAiMappingReviewAction());
      },
      applyAllPendingAiMappingReviews: () => {
        dispatch(acceptPendingAiMappingReviews({ all: true }));
      },

      // Computed - use tree-based count if available, fall back to flat sources
      selectedSourceCount:
        resolveSelectedSourceTables(state).length,
      mappingCount: state.mappingSuggestions.filter(
        (item) => item.sourceAttributes.length > 0
      ).length,

      // Derived source features
      drivingTableId: state.drivingTableId,
      setDrivingTable: (tableId: string | null) =>
        dispatch(setDrivingTableAction({ tableId })),
      relationships: state.relationships,
      setRelationships: (joins) => dispatch(setRelationshipsAction({ joins })),
      relationshipCandidates: state.relationshipCandidates,
      refreshRelationships: () => { void dispatch(fetchRelationships({ forceRefresh: true })); },
      approveRelationshipCandidate: (id) => {
        const candidate = state.relationshipCandidates.find((item) => item.id === id);
        if (candidate) recordRelationshipReview(candidate, "accepted");
        dispatch(approveRelationshipCandidateAction({ id }));
      },
      acceptRelationshipCandidate: (join) => {
        // The caller already placed the (possibly edited) join on the canvas;
        // record what the user actually added and drop the suggestion.
        recordRelationshipReview(join, "accepted");
        if (join.id) dispatch(rejectRelationshipCandidateAction({ id: String(join.id) }));
      },
      rejectRelationshipCandidate: (id) => {
        const candidate = state.relationshipCandidates.find((item) => item.id === id);
        if (candidate) recordRelationshipReview(candidate, "rejected");
        dispatch(rejectRelationshipCandidateAction({ id }));
      },
      derivedSources: state.derivedSources,
      addDerivedSource: (source: DerivedSource) =>
        dispatch(addDerivedSourceAction(source)),
      updateDerivedSource: (source: DerivedSource) =>
        dispatch(updateDerivedSourceAction(source)),
      removeDerivedSource: (id: string) =>
        dispatch(removeDerivedSourceAction({ id })),
      toggleDerivedSource: (id: string) =>
        dispatch(toggleDerivedSourceAction({ id })),
      clearDerivedSources: () => dispatch(clearDerivedSourcesAction()),

      sourceFilterSql: state.sourceFilterSql,
      sourceFilterGroups: state.sourceFilterGroups,
      sourceQuerySql: state.sourceQuerySql,
      sourcePreviewGate,
      sourceValidationSignature,
      sourceValidation: storedSourceValidation,
      setSourcePreviewGate,
      sourceGroupBySql: state.sourceGroupBySql,
      sourceOrderBySql: state.sourceOrderBySql,
      sourceQueryModifiers: state.sourceQueryModifiers,
      setSourceFilterConditions: (payload: {
        sql: string;
        groups: RuleGroup[];
        baseSql?: string;
        groupBySql?: string;
        orderBySql?: string;
      }) =>
        dispatch(setSourceFilterConditionsAction(payload)),

      // UI Mapping state
      mappings: state.mappings,
      selectedMappingIds: state.selectedMappingIds,
      mappingSql: state.mappingSql,
      authoredSqlIsCurrent: selectAuthoredSqlIsCurrent(state),
      authoredSqlSemanticKey: state.authoredSqlSemanticKey,
      unresolvedSourceTables: state.unresolvedSourceTables,
      mappingPreviewSql: state.mappingPreviewSql,
      mappingSqlVariant: state.mappingSqlVariant,
      compiledMappingSql: state.compiledMappingSql,
      compiledMappingScriptSql: state.compiledMappingScriptSql,
      compiledMappingReady: state.compiledMappingReady,
      compiledMappingPreviewSql: state.compiledMappingPreviewSql,
      compiledMappingContextHash: state.compiledMappingContextHash,
      isPreProcessModalOpen: state.isPreProcessModalOpen,
      activeMappingId: state.activeMappingId,
      pendingAiMappingReviews: state.pendingAiMappingReviews,
      aiMappingReviewApplying: state.aiMappingReviewApplying ?? null,
      
      // UI Mapping actions
      applySemanticRefresh: (payload) => dispatch(applySemanticRefreshAction(payload)),
      initializeMappings: (mappings) => dispatch(initializeMappingsAction(mappings)),
      ensureTargetMappings: (mappings) => dispatch(ensureTargetMappingsAction(mappings)),
      updateMapping: (id, updates, options) =>
        dispatch(updateMappingAction({ id, updates, options })),
      selectSheetCandidate: async (mappingId, candidateId, confirm, validateOnly) => {
        await dispatch(selectSheetCandidateThunk({mappingId, candidateId, confirm, validateOnly})).unwrap();
      },
      applyColumnSuggestion: async (mappingId) => {
        const row = store.getState().sttmBuilder.mappings.find(item => item.id === mappingId);
        const fix = row ? columnSuggestion(row) : null;
        const selected = row ? selectedRowCandidate(row) : undefined;
        if (!fix || !selected) throw new Error("No column suggestion is available for this row.");
        const candidate = correctedCandidate(selected, fix);
        dispatch(sheetCandidateColumnCorrected({mappingId, candidate}));
        // Apply as a draft (with undo), then check the corrected definition.
        await dispatch(selectSheetCandidateThunk({mappingId, candidateId: candidate.candidate_id})).unwrap();
        await dispatch(selectSheetCandidateThunk({mappingId, candidateId: candidate.candidate_id, validateOnly: true})).unwrap();
      },
      saveReviewedJoin: (join) => { dispatch(saveReviewedJoinAction(join)); },
      selectJoinReviewSources: (ids) => { dispatch(selectJoinReviewSourcesAction(ids)); },
      undoSheetSuggestion: (mappingId) => { dispatch(undoSheetSuggestionAction(mappingId)); },
      cancelPendingManualMappingEdits: () => dispatch(cancelPendingManualMappingEditsAction()),
      commitPendingManualMappingEdits: () => dispatch(commitPendingManualMappingEditsAction()),
      toggleMappingSelection: (id) => dispatch(toggleMappingSelectionAction({ id })),
      selectAllMappings: (ids, select) => dispatch(selectAllMappingsAction({ ids, select })),
      bulkMarkMapped: (ids) => dispatch(bulkMarkMappedAction({ ids })),
      bulkClearMappings: (ids) => dispatch(bulkClearMappingsAction({ ids })),
      setPreProcessModalOpen: (open, mappingId) => dispatch(setPreProcessModalOpenAction({ open, mappingId })),
      setMappingSql: (sql) => dispatch(setMappingSqlAction({ sql })),
      setMappingPreviewSql: (sql) => dispatch(setMappingPreviewSqlAction({ sql })),
      setMappingSqlVariant: (variant) => dispatch(setMappingSqlVariantAction({ variant })),
      setCompiledMappingResult: (payload) => dispatch(setCompiledMappingResultAction(payload)),
      applyParsedSqlWorkspace: (payload) => dispatch(applyParsedSqlWorkspaceAction(payload)),
    };
  }, [
    state,
    sourcePreviewGate,
    sourceValidationSignature,
    storedSourceValidation,
    setSourcePreviewGate,
    dispatch,
    currentAssistantPage,
    currentAssistantSurface,
    sessionHydrated,
    refreshPreparedWorkspaceContext,
    flushWorkspace,
    getWorkspaceSnapshot,
    workspacePersistenceError,
    workspacePersistenceStatus,
    autoMapCompletionNotice,
    showAutoMapCompletionNotice,
  ]);

  return (
    <SttmBuilderContext.Provider value={value}>
      {children}
    </SttmBuilderContext.Provider>
  );
}

export const useSttmBuilderContext = () => {
  const context = useContext(SttmBuilderContext);

  if (!context) {
    throw new Error(
      "useSttmBuilderContext must be used within SttmBuilderProvider"
    );
  }

  return context;
};
