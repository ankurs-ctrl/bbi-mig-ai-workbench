import { cacheScope, cacheRevision, onCacheIdentityChange, scopedStorageKey } from '@/services/session-cache-scope';
import type { AxiosRequestConfig } from "axios";
import { API_ROUTES } from "@/api/routes";
import { getAuthenticatedReadScope, getStoredDisplayName } from "@/services/authService";
import {
  buildApiEnvelope,
  deleteApiData,
  getApiData,
  patchEnvelopeData,
  postEnvelopeData,
  putEnvelopeData,
} from "@/api/axiosInstance";
import { normalizeProjectAttributeRecord, normalizeProjectAttributeRecords } from "@/features/sttm/mapping/project-attribute-utils";
import { getProjectColorById, PROJECT_COLOR_OPTIONS } from "@/features/projects/project-color-options";
import type { ProjectItem, ProjectPerson } from "@/features/projects/projects-data";

type JsonRecord = Record<string, unknown>;

export type ProjectRecord = {
  project_id: string;
  project_name: string;
  description?: string | null;
  status: string;
  created_by?: string | null;
  created_at?: string | null;
  /** Who made the latest change to the project or any of its mappings. */
  updated_by?: string | null;
  updated_at?: string | null;
  sttm_count: number;
  complete_count: number;
  partial_count: number;
  draft_count: number;
  total_mappings: number;
  mapped_count: number;
  coverage_percent: number;
  firm_value_count?: number;
  sql_upload_count?: number;
  metadata?: JsonRecord | null;
  linked_project_ids?: string[];
};

export type STTMRecord = {
  sttm_id: string;
  project_id: string;
  sttm_name?: string | null;
  description?: string | null;
  target_table?: string | null;
  current_version: number;
  has_unpublished_draft: boolean;
  status: string;
  semantic_bundle_id?: string | null;
  semantic_bundle_hash?: string | null;
  last_snapshot_id?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  /** Who created the mapping, and who changed it last (sent by newer backends). */
  created_by?: string | null;
  updated_by?: string | null;
  /** True while a publish of this mapping is running (sent by newer backends). */
  publish_in_progress?: boolean;
  publish_started_at?: string | null;
  mapping_count: number;
  mapped_count: number;
  coverage_percent: number;
  metadata?: JsonRecord | null;
  linked_mapping_ids?: string[];
  /**
   * Fixed mapping numbers from the server (creation order; deleted and archived
   * mappings keep their place, so numbers never shift): across all projects, and
   * within the mapping's project. Sent by newer backends on list reads.
   */
  serial?: number | null;
  project_serial?: number | null;
};

export type STTMDetail = {
  project?: ProjectRecord | null;
  sttm: STTMRecord;
  latest_snapshot?: JsonRecord | null;
  sources: JsonRecord[];
  mapping_rows: JsonRecord[];
  versions: JsonRecord[];
  agent_artifacts: JsonRecord[];
};

export type SqlImportRecoverySelection = {
  current_snapshot_id: string;
  import_snapshot_id: string;
};

export type SqlImportRecoveryPreview = SqlImportRecoverySelection & { aliases: string[] };

export function previewSqlImportRecovery(sttmId: string) {
  return getApiData<SqlImportRecoveryPreview | null>(API_ROUTES.sttms.sqlImportRecovery(sttmId), { skipGlobalError: true });
}

export type STTMAutosavePayload = {
  sql_import_recovery?: SqlImportRecoverySelection;
  workspace_snapshot: JsonRecord;
  action?: string;
  session_id?: string | null;
  thread_id?: string | null;
  semantic_bundle_id?: string | null;
  semantic_bundle_hash?: string | null;
  mapping_version?: string | null;
  agent_artifacts?: JsonRecord[];
  fir_events?: JsonRecord[];
  metadata?: JsonRecord;
};

export type STTMAutosaveResult = {
  project_id: string;
  sttm_id: string;
  snapshot_id: string;
  has_unpublished_draft: boolean;
  semantic_bundle_id?: string | null;
  semantic_bundle_hash?: string | null;
  /** False when the save matched the latest snapshot (not an edit). */
  content_changed?: boolean;
  post_save_job_id?: string | null;
  post_save_job_status?: string | null;
  [key: string]: unknown;
};

export type STTMPostSaveJobStatus = {
  job_id: string;
  snapshot_id: string;
  sttm_id: string;
  project_id: string;
  job_type: string;
  status: string;
  attempt_count: number;
  error_details?: JsonRecord | null;
};

export type STTMPublishPayload = {
  request_id?: string;
  revision_note?: string | null;
  workspace_snapshot?: JsonRecord | null;
  session_id?: string | null;
  thread_id?: string | null;
  semantic_bundle_id?: string | null;
  semantic_bundle_hash?: string | null;
  mapping_version?: string | null;
  metadata?: JsonRecord;
};

export type ProjectsSummary = {
  projects: ProjectRecord[];
  sttms: STTMRecord[];
};

export type ProjectTemplateTarget = {
  logical_target_key: string;
  table_name: string;
  physical_fqn: string;
  available: boolean;
  column_count: number;
  columns: Array<Record<string, unknown>>;
  missing_columns: string[];
};

export type ProjectTemplateRecord = {
  template_id: string;
  template_version: string;
  label: string;
  source_systems: string[];
  target_contract_id: string;
  target_contract_version: string;
  target_database: string;
  target_schema: string;
  available_targets: ProjectTemplateTarget[];
  missing_targets: ProjectTemplateTarget[];
  unexpected_tables: string[];
};

export type ProjectBootstrapResponse = {
  project: ProjectRecord;
  mappings: STTMRecord[];
  template: ProjectTemplateRecord;
  bootstrap_status: string;
  unavailable_target_tables: string[];
};

export type ProjectCustomRuleRecord = {
  rule_id: string;
  project_id: string;
  rule_name: string;
  description?: string | null;
  expression: string;
  version: number;
  is_latest?: boolean;
  status?: string;
  reused?: boolean;
};

export type ProjectAttributeRecord = {
  attribute_id: string;
  project_id: string;
  project_name?: string | null;
  attribute_name: string;
  attribute_type: string;
  attribute_value: string;
  source_project_id?: string | null;
  source_project_name?: string | null;
  source_attribute_id?: string | null;
  status: string;
  created_by?: string | null;
  updated_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
};

// Project lists, summaries, and immutable STTM snapshot pointers are loaded once and
// kept across navigation (see services/workbench-data.ts). They are read again only
// on the header's Refresh, a sign-in change, or after the user's own change: local
// mutations patch or invalidate the affected entries. Nothing reloads on a timer.
const PROJECT_METADATA_CACHE_TTL_MS = 5 * 60 * 1000;
const PROJECTS_SESSION_CACHE_KEY = "aia-workbench:projects:list:v2";
const PROJECT_SUMMARY_SESSION_CACHE_KEY = "aia-workbench:projects:summary:v2";
const STTM_DETAIL_SESSION_PREFIX = "aia-workbench:sttm:detail:v2:";

const metadataListeners = new Set<() => void>();
export function subscribeProjectMetadata(listener: () => void) {
  metadataListeners.add(listener);
  return () => { metadataListeners.delete(listener); };
}
function notifyProjectMetadata() { metadataListeners.forEach(listener => { try { listener(); } catch { /* Subscribers cannot fail a successful save. */ } }); }

// The user's own change made the project/mapping lists out of date (a project or
// mapping was created, published or restored). The shared workbench data reloads them.
const summariesStaleListeners = new Set<() => void>();
export function onProjectSummariesStale(listener: () => void) {
  summariesStaleListeners.add(listener);
  return () => { summariesStaleListeners.delete(listener); };
}
// A project's firm values were created, changed, deleted or imported.
const attributesWrittenListeners = new Set<(projectId: string) => void>();
export function onProjectAttributesWritten(listener: (projectId: string) => void) {
  attributesWrittenListeners.add(listener);
  return () => { attributesWrittenListeners.delete(listener); };
}
function projectAttributesWritten(projectId: string) {
  invalidateProjectAttributeRequests();
  attributesWrittenListeners.forEach(listener => { try { listener(projectId); } catch { /* Subscribers cannot fail a successful save. */ } });
}
let projectMetadataRevision = 0;
let summaryMutationRevision = 0;
const sttmDetailRevisions = new Map<string, number>();
let projectsCache: { data: ProjectRecord[]; expiresAt: number } | null = null;
let projectsInFlight: Promise<ProjectRecord[]> | null = null;
let summaryCache: { data: ProjectsSummary; expiresAt: number } | null = null;
let summaryInFlight: Promise<ProjectsSummary> | null = null;
const sttmDetailBySnapshotId = new Map<string, STTMDetail>();
const sttmLatestPointers = new Map<string, { snapshotId: string; expiresAt: number }>();
const sttmDetailRequests = new Map<string, Promise<STTMDetail>>();

function hasSessionEntry<T>(entry: { data: T; expiresAt: number } | null): entry is { data: T; expiresAt: number } {
  return Boolean(entry && cacheScope());
}

function readSessionCache<T>(key: string): { data: T; expiresAt: number } | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.sessionStorage.getItem(scopedStorageKey(key));
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as { data?: T; expiresAt?: number };
    if (!parsed || !("data" in parsed) || !Number.isFinite(parsed.expiresAt) || !cacheScope()) {
      window.sessionStorage.removeItem(scopedStorageKey(key));
      return null;
    }
    return { data: parsed.data as T, expiresAt: parsed.expiresAt! };
  } catch {
    return null;
  }
}

function writeSessionCache<T>(key: string, entry: { data: T; expiresAt: number }) {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.setItem(scopedStorageKey(key), JSON.stringify(entry));
  } catch {
    // Session storage is an optimization only. Ignore quota/security failures.
  }
}

function clearSessionProjectCaches() {
  if (typeof window === "undefined") {
    return;
  }
  window.sessionStorage.removeItem(PROJECTS_SESSION_CACHE_KEY);
  window.sessionStorage.removeItem(PROJECT_SUMMARY_SESSION_CACHE_KEY);
  for (let index = window.sessionStorage.length - 1; index >= 0; index -= 1) {
    const key = window.sessionStorage.key(index);
    if (key?.startsWith(STTM_DETAIL_SESSION_PREFIX) || key?.startsWith(PROJECTS_SESSION_CACHE_KEY) || key?.startsWith(PROJECT_SUMMARY_SESSION_CACHE_KEY)) {
      window.sessionStorage.removeItem(key);
    }
  }
}

export function invalidateProjectMetadataCache() {
  projectMetadataRevision++;
  invalidateProjectAttributeRequests();
  projectsCache = null;
  projectsInFlight = null;
  summaryCache = null;
  summaryInFlight = null;
  sttmDetailBySnapshotId.clear();
  sttmLatestPointers.clear();
  sttmDetailRequests.clear();
  clearSessionProjectCaches();
}

// Its own key: start-up clears the usual list copies when it confirms who is signed in.
const SUMMARY_KEPT_FOR_REFRESH_KEY = "aia-workbench:projects:kept-for-refresh:v1";

/**
 * Keeps the projects and mappings lists on screen across the header Refresh, so the
 * screens show them while the fresh copy loads. A busy or failing server then never
 * leaves the lists blank. Read once, by takeProjectsSummaryKeptForRefresh.
 */
export function keepProjectsSummaryWhileRefreshing(summary: ProjectsSummary) {
  writeSessionCache(SUMMARY_KEPT_FOR_REFRESH_KEY, {data: summary, expiresAt: 0});
}

/** The lists kept by the header Refresh for this signed-in user, once (null if none). */
export function takeProjectsSummaryKeptForRefresh(): ProjectsSummary | null {
  const kept = readSessionCache<ProjectsSummary>(SUMMARY_KEPT_FOR_REFRESH_KEY);
  try { window.sessionStorage.removeItem(scopedStorageKey(SUMMARY_KEPT_FOR_REFRESH_KEY)); } catch { /* Optional storage. */ }
  return kept?.data && Array.isArray(kept.data.projects) && Array.isArray(kept.data.sttms) ? kept.data : null;
}

/** Structural changes refresh lists without discarding unrelated opened mappings. */
export function invalidateProjectSummaries() {
  summaryMutationRevision++;
  projectsInFlight = null;
  summaryInFlight = null;
  getCachedProjectsSummary();
  if (summaryCache) {
    summaryCache = {...summaryCache, expiresAt: 0};
    writeSessionCache(PROJECT_SUMMARY_SESSION_CACHE_KEY,summaryCache);
  }
  if (projectsCache) {
    projectsCache = {...projectsCache, expiresAt: 0};
    writeSessionCache(PROJECTS_SESSION_CACHE_KEY,projectsCache);
  }
  summariesStaleListeners.forEach(listener => { try { listener(); } catch { /* Subscribers cannot fail a successful save. */ } });
}

export function removeResourceFromListings(kind: 'project' | 'mapping', id: string) {
  summaryMutationRevision += 1;
  summaryInFlight = null; projectsInFlight = null;
  const cached = getCachedProjectsSummary();
  if (cached) {
    const removed = cached.sttms.filter(row => kind === 'project' ? row.project_id === id : row.sttm_id === id);
    summaryCache = {expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS, data: {
      projects: cached.projects.filter(row => kind !== 'project' || row.project_id !== id).map(row => {
        const children = removed.filter(mapping => mapping.project_id === row.project_id);
        if (!children.length) return row;
        const total = Math.max(0, row.total_mappings - children.reduce((sum, item) => sum + item.mapping_count, 0));
        const mapped = Math.max(0, row.mapped_count - children.reduce((sum, item) => sum + item.mapped_count, 0));
        return {...row, sttm_count: Math.max(0, row.sttm_count - children.length), total_mappings: total, mapped_count: mapped,
          coverage_percent: total ? Math.round(mapped / total * 10000) / 100 : 0,
          complete_count: Math.max(0, row.complete_count - children.filter(item => item.status === 'COMPLETE').length),
          partial_count: Math.max(0, row.partial_count - children.filter(item => item.status === 'PARTIAL').length),
          draft_count: Math.max(0, row.draft_count - children.filter(item => item.status === 'DRAFT').length)};
      }),
      sttms: cached.sttms.filter(row => !removed.includes(row)),
    }};
    writeSessionCache(PROJECT_SUMMARY_SESSION_CACHE_KEY, summaryCache);
    removed.forEach(row => invalidateMappingDetail(row.sttm_id));
    projectsCache = {expiresAt: summaryCache.expiresAt, data: summaryCache.data.projects};
    writeSessionCache(PROJECTS_SESSION_CACHE_KEY, projectsCache);
  }
  if (projectsCache && kind === 'project') {
    projectsCache = {...projectsCache, data: projectsCache.data.filter(row => row.project_id !== id)};
    writeSessionCache(PROJECTS_SESSION_CACHE_KEY, projectsCache);
  }
  notifyProjectMetadata();
}

function invalidateMappingDetail(sttmId: string) {
  sttmDetailRevisions.set(sttmId,(sttmDetailRevisions.get(sttmId) ?? 0)+1);
  const pointer=sttmLatestPointers.get(sttmId);
  if (pointer) sttmDetailBySnapshotId.delete(pointer.snapshotId);
  sttmLatestPointers.delete(sttmId);
  sttmDetailRequests.delete(sttmId);
  try { window.sessionStorage.removeItem(scopedStorageKey(`${STTM_DETAIL_SESSION_PREFIX}${sttmId}`)); } catch { /* Optional storage. */ }
}

/** Return the already-loaded project/STTM summary without starting a request. */
export function getCachedProjectsSummary(): ProjectsSummary | null {
  if (hasSessionEntry(summaryCache)) {
    return summaryCache.data;
  }
  const cachedSummary = readSessionCache<ProjectsSummary>(PROJECT_SUMMARY_SESSION_CACHE_KEY);
  if (!hasSessionEntry(cachedSummary)) {
    return null;
  }
  summaryCache = cachedSummary;
  projectsCache = {
    data: cachedSummary.data.projects,
    expiresAt: cachedSummary.expiresAt,
  };
  return cachedSummary.data;
}

function initialsFor(name?: string | null) {
  const value = (name || "AI Workbench").trim();
  const parts = value.split(/\s+/).filter(Boolean);
  return (parts.length > 1 ? `${parts[0][0]}${parts[1][0]}` : value.slice(0, 2)).toUpperCase();
}

function formatTimestamp(value?: string | null) {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  const day = date.getDate().toString().padStart(2, "0");
  const month = date.toLocaleString("en-GB", { month: "short" });
  const year = date.getFullYear();
  const hours = date.getHours().toString().padStart(2, "0");
  const minutes = date.getMinutes().toString().padStart(2, "0");
  return `${day} ${month} ${year} · ${hours}:${minutes}`;
}

function personFor(name?: string | null, timestamp?: string | null): ProjectPerson {
  return {
    initials: initialsFor(name),
    name: name || "AI Workbench",
    timestamp: formatTimestamp(timestamp),
  };
}

function colorForRecord(record: ProjectRecord) {
  const metadata = record.metadata ?? {};
  const configuredId = typeof metadata.theme_color_id === "string" ? metadata.theme_color_id : "";
  if (configuredId) {
    return getProjectColorById(configuredId);
  }
  const index = Math.abs(
    Array.from(record.project_id || record.project_name).reduce(
      (hash, char) => (hash * 31 + char.charCodeAt(0)) | 0,
      0,
    ),
  ) % PROJECT_COLOR_OPTIONS.length;
  return PROJECT_COLOR_OPTIONS[index];
}

/** The description, or "" when there is none (older projects saved a placeholder sentence). */
export function projectDescriptionText(value?: string | null) {
  const text = (value ?? "").trim();
  return text && !/^No description yet\.?$/i.test(text) ? text : "";
}

export function projectRecordToItem(record: ProjectRecord): ProjectItem {
  const color = colorForRecord(record);
  const createdBy = personFor(record.created_by, record.created_at);
  const modifiedBy = personFor(record.updated_by || record.created_by, record.updated_at ?? record.created_at);

  return {
    id: record.project_id,
    name: record.project_name,
    description: projectDescriptionText(record.description),
    themeColor: color.color,
    themeBg: color.bg,
    themeBorder: color.color,
    coveragePercent: Math.round(record.coverage_percent || 0),
    coverageBarColor: color.color,
    // The number of mappings (STTMs), as the dashboard and All Mappings count them.
    // ``total_mappings`` counts target-column rows and only feeds coverage.
    totalMappings: record.sttm_count || 0,
    completeCount: record.complete_count || 0,
    partialCount: record.partial_count || 0,
    draftCount: record.draft_count || 0,
    firmValueCount: record.firm_value_count || 0,
    sqlUploadCount: record.sql_upload_count || 0,
    createdBy,
    lastModifiedBy: modifiedBy,
    domain: typeof record.metadata?.domain === "string" ? record.metadata.domain : undefined,
    intendedOutcome: typeof record.metadata?.intended_outcome === "string" ? record.metadata.intended_outcome : undefined,
    businessProcess: typeof record.metadata?.business_process === "string" ? record.metadata.business_process : undefined,
    owner: typeof record.metadata?.owner === "string" ? record.metadata.owner : undefined,
    linkedProjectIds: record.linked_project_ids ?? [],
  };
}

export async function listProjects(refresh = false): Promise<ProjectRecord[]> {
  if (!refresh && !hasSessionEntry(projectsCache)) {
    const summary=getCachedProjectsSummary();
    if (!summary) projectsCache=readSessionCache<ProjectRecord[]>(PROJECTS_SESSION_CACHE_KEY);
  }
  if (!refresh && hasSessionEntry(projectsCache)) {
    return projectsCache.data;
  }
  if (projectsInFlight) {
    return projectsInFlight;
  }
  const revision = cacheRevision();
  const metadataRevision = projectMetadataRevision;
  const mutationRevision = summaryMutationRevision;
  projectsInFlight = getApiData<ProjectRecord[]>(API_ROUTES.projects.list, {
    skipGlobalError: true,
    timeout: 25000,
  })
    .then((projects) => {
      if (revision !== cacheRevision() || metadataRevision !== projectMetadataRevision || mutationRevision !== summaryMutationRevision) throw new Error("Session changed during project retrieval.");
      projectsCache = {
        data: projects,
        expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS,
      };
      writeSessionCache(PROJECTS_SESSION_CACHE_KEY, projectsCache);
      return projects;
    })
    .finally(() => {
      if (metadataRevision === projectMetadataRevision && mutationRevision === summaryMutationRevision) projectsInFlight = null;
    });
  return projectsInFlight;
}

export async function createProject(params: {
  project_name: string;
  description?: string | null;
  theme_color_id?: string;
  domain?: string | null;
  intended_outcome?: string | null;
  business_process?: string | null;
  owner?: string | null;
  linked_project_ids?: string[];
}): Promise<ProjectRecord> {
  const project = await postEnvelopeData<ProjectRecord>(
    API_ROUTES.projects.create,
    buildApiEnvelope(
      "projects.create",
      {
        project_name: params.project_name,
        description: params.description ?? "",
        metadata: {
          theme_color_id: params.theme_color_id,
          domain: params.domain,
          intended_outcome: params.intended_outcome,
          business_process: params.business_process,
          owner: params.owner,
        },
        precedent_links: (params.linked_project_ids ?? []).map((projectId, index) => ({
          precedent_project_id: projectId,
          priority: Math.max(1, 100 - index),
          knowledge_categories: [
            "column_mapping",
            "relationship",
            "transformation",
            "query_shaping",
            "derived_lineage",
          ],
          allow_project_specific_values: false,
        })),
      },
      {},
    ),
    { timeout: 90000 },
  );
  invalidateProjectSummaries();
  return project;
}

export async function listProjectTemplates(): Promise<ProjectTemplateRecord[]> {
  return getApiData<ProjectTemplateRecord[]>(API_ROUTES.projects.templates, {
    skipGlobalError: true,
    timeout: 30000,
  });
}

export async function createProjectFromTemplate(params: {
  project_name: string;
  description?: string | null;
  theme_color_id?: string;
  domain?: string | null;
  intended_outcome?: string | null;
  business_process?: string | null;
  owner?: string | null;
  linked_project_ids?: string[];
  template_id: string;
  source_system_key: string;
  bootstrap_mode: "AUTO" | "EMPTY";
  idempotency_key: string;
  selected_target_tables?: string[];
}): Promise<ProjectBootstrapResponse> {
  const result = await postEnvelopeData<ProjectBootstrapResponse>(
    API_ROUTES.projects.createFromTemplate,
    buildApiEnvelope("projects.create_from_template", {
      project_name: params.project_name,
      description: params.description ?? "",
      template_id: params.template_id,
      source_system_key: params.source_system_key,
      bootstrap_mode: params.bootstrap_mode,
      idempotency_key: params.idempotency_key,
      selected_target_tables: params.selected_target_tables,
      metadata: {
        theme_color_id: params.theme_color_id,
        domain: params.domain,
        intended_outcome: params.intended_outcome,
        business_process: params.business_process,
        owner: params.owner,
      },
      precedent_links: (params.linked_project_ids ?? []).map((projectId, index) => ({
        precedent_project_id: projectId,
        priority: Math.max(1, 100 - index),
        knowledge_categories: [
          "column_mapping", "relationship", "transformation", "query_shaping", "derived_lineage",
        ],
        allow_project_specific_values: false,
      })),
    }),
    // Bootstrap commits all selected target shells in one transaction; a ten-table
    // project can exceed the generic 90-second write budget on a cold warehouse.
    { timeout: 300000 },
  );
  invalidateProjectSummaries();
  return result;
}

/** One project's mappings (STTMs) with their row counts — the per-project mappings API. */
export type MappingStatusTotals = { total: number; complete: number; partial: number; draft: number };
export type STTMListItem = STTMRecord & { serial: number; project_name?: string | null };
export type MappingsPage = {
  items: STTMListItem[];
  total: number;
  totals: MappingStatusTotals;
  projects: { project_id: string; project_name: string }[];
};
export type MappingsPageParams = {
  q?: string;
  status?: string;
  sort?: string;
  offset?: number;
  limit?: number;
  /** With projectId "all": only this project's mappings. */
  project?: string;
};

/**
 * One page of mappings, searched, filtered and sorted by the server.
 * Use projectId "all" for every project (the Mappings screen).
 */
export async function getMappingsPage(
  projectId: string,
  params: MappingsPageParams,
  signal?: AbortSignal,
): Promise<MappingsPage> {
  const query: Record<string, string | number> = { limit: params.limit ?? 10 };
  if (params.q) query.q = params.q;
  if (params.status && params.status !== "all") query.status = params.status;
  if (params.sort && params.sort !== "latest-first") query.sort = params.sort;
  if (params.offset) query.offset = params.offset;
  if (params.project && params.project !== "all") query.project = params.project;
  const result = await getApiData<Partial<MappingsPage>>(API_ROUTES.projects.sttms(projectId), {
    params: query,
    signal,
    skipGlobalError: true,
    timeout: 45000,
    headers: { "Cache-Control": "no-cache" },
  });
  const items = result.items ?? [];
  return {
    items,
    total: result.total ?? items.length,
    totals: result.totals ?? { total: items.length, complete: 0, partial: 0, draft: 0 },
    projects: result.projects ?? [],
  };
}

export async function listProjectSttms(projectId: string, signal?: AbortSignal): Promise<STTMRecord[]> {
  return getApiData<STTMRecord[]>(API_ROUTES.projects.sttms(projectId), {
    skipGlobalError: true,
    timeout: 45000,
    signal,
    headers: { "Cache-Control": "no-cache" },
  });
}

// Projects seen on the Projects screen, so the project screen can show its header
// (name, description, counts) without another request.
const OPENED_PROJECT_STORAGE_PREFIX = "aia-opened-project:";
const knownProjectRecords = new Map<string, ProjectRecord>();

export function rememberProjectRecords(records: ProjectRecord[]) {
  for (const record of records) knownProjectRecords.set(String(record.project_id), record);
}

/** Called when a project is opened; kept for this browser tab so a reload still has the header. */
export function rememberOpenedProject(projectId: string) {
  const record = knownProjectRecords.get(String(projectId));
  if (!record || typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(scopedStorageKey(OPENED_PROJECT_STORAGE_PREFIX + projectId), JSON.stringify(record));
  } catch {
    // The in-memory copy is still used.
  }
}

/** The project's details from the Projects screen, if it has been seen in this tab. */
export function getRememberedProject(projectId: string): ProjectRecord | null {
  const known = knownProjectRecords.get(String(projectId));
  if (known) return known;
  if (typeof window !== "undefined") {
    try {
      const raw = window.sessionStorage.getItem(scopedStorageKey(OPENED_PROJECT_STORAGE_PREFIX + projectId));
      if (raw) return JSON.parse(raw) as ProjectRecord;
    } catch {
      // Fall through to the cached summary.
    }
  }
  return getCachedProjectsSummary()?.projects.find((item) => String(item.project_id) === String(projectId)) ?? null;
}

const projectAttributeRequests = new Map<string, Promise<ProjectAttributeRecord[]>>();
let projectAttributeRevision = 0;
const projectAttributeCache = new Map<string, {records: ProjectAttributeRecord[]; expiresAt: number}>();
const PROJECT_ATTRIBUTE_CACHE_MS = 60_000;

export function readCachedProjectAttributes(projectId: string): ProjectAttributeRecord[] | undefined {
  const scope = getAuthenticatedReadScope();
  if (typeof window === "undefined" || scope === null) return undefined;
  const key = JSON.stringify([scope, projectId]);
  const cached = projectAttributeCache.get(key);
  if (!cached) return undefined;
  if (cached.expiresAt <= Date.now()) {
    projectAttributeCache.delete(key);
    return undefined;
  }
  return cached.records.map(record => ({...record}));
}

export function invalidateProjectAttributeRequests() {
  projectAttributeRevision += 1;
  projectAttributeRequests.clear();
  projectAttributeCache.clear();
}

export async function listProjectCustomRules(projectId: string): Promise<ProjectCustomRuleRecord[]> {
  const payload = await getApiData<unknown>(API_ROUTES.projects.customRules(projectId), {
    skipGlobalError: true,
    timeout: 30000,
  });
  const rows = Array.isArray(payload) ? payload : [];
  return rows
    .map((row): ProjectCustomRuleRecord | null => {
      if (!row || typeof row !== "object") return null;
      const record = row as Record<string, unknown>;
      const ruleId = String(record.rule_id ?? "").trim();
      const ruleName = String(record.rule_name ?? "").trim();
      const expression = String(record.expression ?? "").trim();
      if (!ruleId || !ruleName || !expression) return null;
      const version = Number(record.version ?? 1);
      return {
        rule_id: ruleId,
        project_id: String(record.project_id ?? projectId),
        rule_name: ruleName,
        description: String(record.description ?? "").trim() || null,
        expression,
        version: Number.isFinite(version) ? version : 1,
        is_latest: record.is_latest !== false,
        status: String(record.status ?? "ACTIVE"),
        reused: record.reused === true,
      } satisfies ProjectCustomRuleRecord;
    })
    .filter((row): row is ProjectCustomRuleRecord => Boolean(row))
    .sort((left, right) => left.rule_name.localeCompare(right.rule_name));
}

export async function saveProjectCustomRule(
  projectId: string,
  payload: {
    rule_name: string;
    description?: string | null;
    expression: string;
    origin_sttm_id?: string | null;
    on_conflict?: "ask" | "overwrite";
  },
): Promise<ProjectCustomRuleRecord> {
  return postEnvelopeData<ProjectCustomRuleRecord>(
    API_ROUTES.projects.customRules(projectId),
    buildApiEnvelope("projects.custom_rules.save", payload, { project_id: projectId }),
    { skipGlobalError: true },
  );
}

export async function renameProjectCustomRule(
  projectId: string,
  ruleId: string,
  payload: { rule_name: string; expression: string },
): Promise<ProjectCustomRuleRecord> {
  return patchEnvelopeData<ProjectCustomRuleRecord>(
    API_ROUTES.projects.customRule(projectId, ruleId),
    buildApiEnvelope("projects.custom_rules.rename", payload, {
      project_id: projectId,
      rule_id: ruleId,
    }),
    { skipGlobalError: true },
  );
}

export async function deleteProjectCustomRule(
  projectId: string,
  ruleId: string,
): Promise<ProjectCustomRuleRecord> {
  return deleteApiData<ProjectCustomRuleRecord>(
    API_ROUTES.projects.customRule(projectId, ruleId),
    { skipGlobalError: true },
  );
}

export async function listProjectAttributes(
  projectId: string,
  signal?: AbortSignal,
  options?: { bypassCache?: boolean; useCached?: boolean },
): Promise<ProjectAttributeRecord[]> {
  const scope = getAuthenticatedReadScope();
  const revision = projectAttributeRevision;
  const key = JSON.stringify([scope, projectId]);
  if (signal?.aborted) throw new DOMException('Aborted','AbortError');
  // Only authenticated workspace consumers may opt into completed reads.
  const share = typeof window !== "undefined" && scope !== null && !signal;
  if (share && options?.useCached && !options.bypassCache) {
    const cached = readCachedProjectAttributes(projectId);
    if (cached) return cached;
  }
  // A fresh read bypasses completed caches, but identical in-flight reads
  // still share one caller-scoped request (several workspace hooks mount together).
  const existing = share ? projectAttributeRequests.get(key) : undefined;
  if (existing) return existing.then(records => records.map(record => ({ ...record })));
  const pending = getApiData<unknown>(API_ROUTES.projects.attributes(projectId), {
    skipGlobalError: true,
    timeout: 30000,
    signal,
    // Local dev can replay an older copy of this GET from disk. This flag
    // tells that copy to step aside and read the rows stored now.
    params: options?.bypassCache || options?.useCached ? { force_refresh: 1 } : undefined,
  }).then(payload => {
    if (revision !== projectAttributeRevision) throw new Error("Project values changed during retrieval; reload them.");
    if (share && scope !== getAuthenticatedReadScope()) throw new Error("Authenticated session changed; reload project values.");
    const records = normalizeProjectAttributeRecords(payload, projectId);
    if (share) projectAttributeCache.set(key, {records, expiresAt: Date.now() + PROJECT_ATTRIBUTE_CACHE_MS});
    return records;
  });
  if (share) projectAttributeRequests.set(key, pending);
  try {
    return (await pending).map(record => ({ ...record }));
  } finally {
    if (projectAttributeRequests.get(key) === pending) projectAttributeRequests.delete(key);
  }
}

/** Firm values of every active project, in one request (each record has its project_id). */
export async function listAllProjectAttributes(): Promise<ProjectAttributeRecord[]> {
  const payload = await getApiData<unknown>(API_ROUTES.projects.attributes("all"), {
    skipGlobalError: true,
    timeout: 45000,
    headers: { "Cache-Control": "no-cache" },
  });
  const rows = Array.isArray(payload) ? payload : [];
  return rows
    .map((row) => normalizeProjectAttributeRecord(row))
    .filter((row): row is ProjectAttributeRecord => Boolean(row));
}

export async function createProjectAttribute(
  projectId: string,
  payload: { attribute_name: string; attribute_type: string; attribute_value: string },
  signal?: AbortSignal,
): Promise<ProjectAttributeRecord> {
  const result = await postEnvelopeData<ProjectAttributeRecord>(
    API_ROUTES.projects.attributes(projectId),
    buildApiEnvelope("projects.attributes.create", payload, { project_id: projectId }),
    { signal, skipGlobalError: true },
  );
  projectAttributesWritten(projectId);
  return result;
}

export async function upsertProjectAttributes(
  projectId: string,
  attributes: Array<{
    attribute_name: string;
    attribute_type: string;
    attribute_value: string;
  }>,
  signal?: AbortSignal,
  onConflict?: "review" | "keep" | "replace",
): Promise<{
  attributes: ProjectAttributeRecord[];
  created_count: number;
  unchanged_count: number;
  conflicting_names?: string[];
}> {
  const result = await postEnvelopeData<{ attributes: ProjectAttributeRecord[]; created_count: number; unchanged_count: number; conflicting_names?: string[] }>(
    API_ROUTES.projects.batchUpsertAttributes(projectId),
    buildApiEnvelope(
      "projects.attributes.batch_upsert",
      { attributes, on_conflict: onConflict },
      { project_id: projectId },
    ),
    { signal, skipGlobalError: true },
  );
  projectAttributesWritten(projectId);
  return result;
}

export type ProjectAttributeUsages = {
  attribute_id: string;
  attribute_name: string;
  mappings: string[];
  custom_rules: string[];
};

/** Mappings and custom rules in the project that use this firm value by name. */
export async function getProjectAttributeUsages(
  projectId: string,
  attributeId: string,
  signal?: AbortSignal,
): Promise<ProjectAttributeUsages> {
  const result = await getApiData<Partial<ProjectAttributeUsages>>(
    API_ROUTES.projects.attributeUsages(projectId, attributeId),
    { signal, skipGlobalError: true, timeout: 30000, headers: { "Cache-Control": "no-cache" } },
  );
  return {
    attribute_id: result.attribute_id ?? attributeId,
    attribute_name: result.attribute_name ?? "",
    mappings: result.mappings ?? [],
    custom_rules: result.custom_rules ?? [],
  };
}

export async function updateProjectAttribute(
  projectId: string,
  attributeId: string,
  payload: {
    attribute_name?: string;
    attribute_type?: string;
    attribute_value?: string;
    status?: "ACTIVE" | "INACTIVE";
  },
): Promise<ProjectAttributeRecord> {
  const result = await putEnvelopeData<ProjectAttributeRecord>(
    API_ROUTES.projects.attribute(projectId, attributeId),
    buildApiEnvelope("projects.attributes.update", payload, {
      project_id: projectId,
      attribute_id: attributeId,
    }),
    { skipGlobalError: true },
  );
  projectAttributesWritten(projectId);
  return result;
}

export async function deleteProjectAttribute(
  projectId: string,
  attributeId: string,
): Promise<void> {
  await deleteApiData(API_ROUTES.projects.attribute(projectId, attributeId), {
    skipGlobalError: true,
  });
  projectAttributesWritten(projectId);
}

export async function importProjectAttributes(
  projectId: string,
  payload: {
    source_project_id: string;
    attribute_ids: string[];
    overwrite_existing?: boolean;
  },
): Promise<ProjectAttributeRecord[]> {
  const result = await postEnvelopeData<ProjectAttributeRecord[]>(
    API_ROUTES.projects.importAttributes(projectId),
    buildApiEnvelope("projects.attributes.import", payload, { project_id: projectId }),
  );
  projectAttributesWritten(projectId);
  return result;
}

/**
 * Fetch all projects and all STTMs in a single request.
 * Avoids the N+1 pattern of listing projects then fetching per-project STTMs.
 * The caller groups STTMs by project_id client-side.
 */
export type ProjectsSummaryTotals = {
  project_count: number;
  total_mappings: number;
  complete: number;
  in_progress: number;
};

export type ProjectsPage = {
  projects: ProjectRecord[];
  /** Number of projects matching the search, across all pages. */
  total: number;
  /** Footer totals across all matching projects. */
  totals: ProjectsSummaryTotals;
};

/**
 * One page of projects from the projects summary API, searched and paged by the server
 * (``q`` matches name or description). Each project carries its firm value and SQL upload
 * counts. Not cached, so other screens keep the full projects summary.
 */
export async function getProjectsPage(
  params: { q?: string; offset?: number; limit?: number },
  signal?: AbortSignal,
): Promise<ProjectsPage> {
  const query: Record<string, string | number> = {};
  if (params.q) query.q = params.q;
  if (params.offset) query.offset = params.offset;
  if (params.limit) query.limit = params.limit;
  const result = await getApiData<{
    projects?: ProjectRecord[];
    total?: number | null;
    totals?: ProjectsSummaryTotals | null;
  }>(API_ROUTES.projects.summary, {
    params: query,
    signal,
    skipGlobalError: true,
    timeout: 30000,
    headers: { "Cache-Control": "no-cache" },
  });
  const projects = result.projects ?? [];
  rememberProjectRecords(projects);
  return {
    projects,
    total: result.total ?? projects.length,
    totals: result.totals ?? { project_count: projects.length, total_mappings: 0, complete: 0, in_progress: 0 },
  };
}

export async function getAllProjectsSummary(refresh = false): Promise<ProjectsSummary> {
  const cachedSummary = getCachedProjectsSummary();
  if (!refresh && cachedSummary) {
    return cachedSummary;
  }
  if (summaryInFlight) {
    return summaryInFlight;
  }
  const revision = cacheRevision();
  const metadataRevision = projectMetadataRevision;
  const mutationRevision = summaryMutationRevision;
  const detailVersions = new Map(sttmDetailRevisions);
  summaryInFlight = getApiData<ProjectsSummary>(API_ROUTES.projects.summary, {
    headers: {'Cache-Control': 'no-cache'},
    skipGlobalError: true,
    // The server can be slow while a long publish is still finishing.
    timeout: 90000,
  })
    .then((summary) => {
      if (revision !== cacheRevision() || metadataRevision !== projectMetadataRevision || mutationRevision !== summaryMutationRevision) throw new Error("Session changed during summary retrieval.");
      // A newer server snapshot invalidates only its detail cache. Never use a
      // late aggregate read to discard a local save made while it was in flight.
      for (const row of summary.sttms) {
        const pointer=sttmLatestPointers.get(row.sttm_id);
        if (pointer && row.last_snapshot_id && pointer.snapshotId !== row.last_snapshot_id
            && (detailVersions.get(row.sttm_id) ?? 0)===(sttmDetailRevisions.get(row.sttm_id) ?? 0)) {
          invalidateMappingDetail(row.sttm_id);
        }
      }
      summaryCache = {
        data: summary,
        expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS,
      };
      projectsCache = {
        data: summary.projects,
        expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS,
      };
      writeSessionCache(PROJECT_SUMMARY_SESSION_CACHE_KEY, summaryCache);
      writeSessionCache(PROJECTS_SESSION_CACHE_KEY, projectsCache);
      rememberProjectRecords(summary.projects);
      notifyProjectMetadata();
      return summary;
    })
    .finally(() => {
      if (metadataRevision === projectMetadataRevision && mutationRevision === summaryMutationRevision) summaryInFlight = null;
    });
  return summaryInFlight;
}

export async function createProjectSttm(
  projectId: string,
  payload: JsonRecord,
  signal?: AbortSignal,
): Promise<STTMRecord> {
  const sttm = await postEnvelopeData<STTMRecord>(
    API_ROUTES.projects.sttms(projectId),
    buildApiEnvelope("projects.sttms.create", payload, { project_id: projectId }),
    { timeout: 90000, signal },
  );
  invalidateProjectSummaries();
  return sttm;
}

export async function getSttm(
  sttmId: string,
  /** quietErrors: the caller shows any failure itself (no automatic error pop-up). */
  options?: { includeHistory?: boolean; forceRefresh?: boolean; quietErrors?: boolean },
): Promise<STTMDetail> {
  const detail = options?.includeHistory
    ? await getApiData<STTMDetail>(`${API_ROUTES.sttms.get(sttmId)}?include_history=true`)
    : await readSttmDetail(sttmId, Boolean(options?.forceRefresh), true, Boolean(options?.quietErrors));
  rememberMappingProject(detail.project);
  return detail;
}

/**
 * The mapping's project, so Back from the mapping can show the project screen header at once.
 * A record from the Projects screen is kept when there is one: it also has the firm value
 * and SQL upload counts.
 */
function rememberMappingProject(project?: ProjectRecord | null) {
  if (!project?.project_id) return;
  const id = String(project.project_id);
  if (!knownProjectRecords.has(id)) rememberProjectRecords([project]);
  rememberOpenedProject(id);
}

async function readSttmDetail(sttmId: string, forceRefresh: boolean, retrySuperseded: boolean, quietErrors = false): Promise<STTMDetail> {
  if (forceRefresh) {
    sttmDetailRevisions.set(sttmId,(sttmDetailRevisions.get(sttmId) ?? 0)+1);
    sttmLatestPointers.delete(sttmId);
    sttmDetailRequests.delete(sttmId);
    if (typeof window !== "undefined") {
      window.sessionStorage.removeItem(scopedStorageKey(`${STTM_DETAIL_SESSION_PREFIX}${sttmId}`));
    }
  }
  const pointer = sttmLatestPointers.get(sttmId);
  if (!forceRefresh && pointer && cacheScope()) {
    const immutableSnapshot = sttmDetailBySnapshotId.get(pointer.snapshotId);
    if (immutableSnapshot) return immutableSnapshot;
  }
  const sessionDetail = forceRefresh
    ? null
    : readSessionCache<STTMDetail>(`${STTM_DETAIL_SESSION_PREFIX}${sttmId}`);
  if (hasSessionEntry(sessionDetail)) {
    const snapshot = sessionDetail.data.latest_snapshot ?? {};
    const snapshotId = String(
      sessionDetail.data.sttm.last_snapshot_id ?? snapshot.snapshot_id ?? `draft:${sttmId}`,
    );
    sttmDetailBySnapshotId.set(snapshotId, sessionDetail.data);
    sttmLatestPointers.set(sttmId, { snapshotId, expiresAt: sessionDetail.expiresAt });
    return sessionDetail.data;
  }
  const pending = sttmDetailRequests.get(sttmId);
  if (pending) return pending;
  const revision = cacheRevision();
  const metadataRevision = projectMetadataRevision;
  const detailRevision = sttmDetailRevisions.get(sttmId) ?? 0;
  const request = getApiData<STTMDetail>(
    `${API_ROUTES.sttms.get(sttmId)}${forceRefresh ? '?force_refresh=true' : ''}`,
    quietErrors ? { skipGlobalError: true } : undefined,
  )
    .then((detail): STTMDetail | Promise<STTMDetail> => {
      if (revision !== cacheRevision()) throw new Error("Session changed during mapping retrieval.");
      if (metadataRevision !== projectMetadataRevision || detailRevision !== (sttmDetailRevisions.get(sttmId) ?? 0)) {
        const replacement = sttmDetailRequests.get(sttmId);
        if (replacement && replacement !== request) return replacement;
        if (!retrySuperseded) throw new Error("The mapping was refreshed while it was loading. Please retry.");
        return readSttmDetail(sttmId, true, false, quietErrors);
      }
      const snapshot = detail.latest_snapshot ?? {};
      const snapshotId = String(
        detail.sttm.last_snapshot_id ?? snapshot.snapshot_id ?? `draft:${sttmId}`,
      );
      sttmDetailBySnapshotId.set(snapshotId, detail);
      sttmLatestPointers.set(sttmId, {
        snapshotId,
        expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS,
      });
      writeSessionCache(`${STTM_DETAIL_SESSION_PREFIX}${sttmId}`, {
        data: detail,
        expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS,
      });
      return detail;
    })
    .finally(() => { if (sttmDetailRequests.get(sttmId) === request) sttmDetailRequests.delete(sttmId); });
  sttmDetailRequests.set(sttmId, request);
  return request;
}

export async function autosaveSttm(
  sttmId: string,
  payload: STTMAutosavePayload,
): Promise<STTMAutosaveResult> {
  const identityRevision = cacheRevision();
  const result = await postEnvelopeData<STTMAutosaveResult>(
    API_ROUTES.sttms.autosave(sttmId),
    buildApiEnvelope("sttms.autosave", payload, { sttm_id: sttmId }),
    // Snowflake-backed autosaves update the durable snapshot plus normalized
    // source/mapping/FIR projections. Allow that write to finish instead of
    // reporting a false failure at the global 30-second request limit.
    { skipGlobalError: true, timeout: 120_000 },
  );
  if (identityRevision !== cacheRevision()) throw new Error("Session changed during autosave.");
  sttmDetailRevisions.set(sttmId,(sttmDetailRevisions.get(sttmId) ?? 0)+1);
  sttmDetailRequests.delete(sttmId);
  const pointer = sttmLatestPointers.get(sttmId);
  if (payload.sql_import_recovery) {
    invalidateMappingDetail(sttmId);
    return result;
  }
  const priorDetail = pointer ? sttmDetailBySnapshotId.get(pointer.snapshotId) : null;
  if (priorDetail) {
    const nextDetail: STTMDetail = {
      ...priorDetail,
      sttm: {
        ...priorDetail.sttm,
        last_snapshot_id: result.snapshot_id,
        has_unpublished_draft: result.has_unpublished_draft,
        ...('semantic_bundle_id' in result ? {semantic_bundle_id:result.semantic_bundle_id} : {}),
        ...('semantic_bundle_hash' in result ? {semantic_bundle_hash:result.semantic_bundle_hash} : {}),
      },
      latest_snapshot: {
        ...(payload.workspace_snapshot ?? {}),
        snapshot_id: result.snapshot_id,
      },
      sources: Array.isArray(payload.workspace_snapshot.source_tables)
        ? payload.workspace_snapshot.source_tables
        : priorDetail.sources,
      mapping_rows: Array.isArray(payload.workspace_snapshot.mapping_rows)
        ? payload.workspace_snapshot.mapping_rows
        : priorDetail.mapping_rows,
    };
    if (pointer && pointer.snapshotId !== result.snapshot_id)
      sttmDetailBySnapshotId.delete(pointer.snapshotId); // Retain every opened mapping's current detail, not obsolete autosaves.
    sttmDetailBySnapshotId.set(result.snapshot_id, nextDetail);
    sttmLatestPointers.set(sttmId, {
      snapshotId: result.snapshot_id,
      expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS,
    });
    writeSessionCache(`${STTM_DETAIL_SESSION_PREFIX}${sttmId}`, {
      data: nextDetail,
      expiresAt: Date.now() + PROJECT_METADATA_CACHE_TTL_MS,
    });
  }
  // A real edit moves the mapping to the top of "Latest first" lists; a save that
  // matched the latest snapshot (e.g. reopening a mapping) must not.
  const contentChanged = result.content_changed !== false;
  // The signed-in user made this change: show them as the mapping's and the project's
  // last modifier now, as the server will after the next Refresh.
  const myName = getStoredDisplayName();
  const lastChange = contentChanged
    ? {updated_at:new Date().toISOString(), ...(myName ? {updated_by:myName} : {})}
    : null;
  if (!summaryCache) {
    getCachedProjectsSummary();
  }
  if (summaryCache) {
    const mappingRows = Array.isArray(payload.workspace_snapshot.mapping_rows)
      ? payload.workspace_snapshot.mapping_rows as JsonRecord[]
      : null;
    const mappedCount = mappingRows?.filter(
      (row) => String(row.status ?? "").toUpperCase() === "MAPPED",
    ).length;
    const nextSummaryCache = {
      ...summaryCache,
      data: {
        ...summaryCache.data,
        sttms: summaryCache.data.sttms.map((sttm) => {
          if (sttm.sttm_id !== sttmId) return sttm;
          const next = {
            ...sttm,
            has_unpublished_draft:result.has_unpublished_draft,
            ...('semantic_bundle_id' in result ? {semantic_bundle_id:result.semantic_bundle_id} : {}),
            ...('semantic_bundle_hash' in result ? {semantic_bundle_hash:result.semantic_bundle_hash} : {}),
            mapping_count:mappingRows?.length ?? sttm.mapping_count,
            mapped_count:mappedCount ?? sttm.mapped_count,
            coverage_percent:mappingRows?.length ? Math.round(((mappedCount ?? 0)/mappingRows.length)*100)
              : mappingRows ? 0 : sttm.coverage_percent,
            ...(lastChange ?? {}),
          };
          return JSON.stringify(next) === JSON.stringify(sttm) ? sttm : {...next,last_snapshot_id:result.snapshot_id};
        }),
      },
    };
    const changed = nextSummaryCache.data.sttms.some((row,index) => row !== summaryCache!.data.sttms[index]);
    if (changed) {
      summaryMutationRevision++; // Only changed summary fields fence older aggregate reads.
      summaryInFlight = null; projectsInFlight = null;
      const affected = nextSummaryCache.data.sttms.find(row=>row.sttm_id===sttmId);
      const prior = summaryCache.data.sttms.find(row=>row.sttm_id===sttmId);
      nextSummaryCache.data.projects = summaryCache.data.projects.map(project => {
        if (!affected || !prior || project.project_id !== affected.project_id) return project;
        const total = project.total_mappings + (affected.mapping_count ?? 0) - (prior.mapping_count ?? 0);
        const mapped = project.mapped_count + (affected.mapped_count ?? 0) - (prior.mapped_count ?? 0);
        if (total === project.total_mappings && mapped === project.mapped_count)
          return lastChange ? {...project,...lastChange} : project;
        return {...project,...lastChange,total_mappings:total,mapped_count:mapped,coverage_percent:total ? Math.round(mapped/total*10000)/100 : 0};
      });
      summaryCache = nextSummaryCache;
      projectsCache = {data:nextSummaryCache.data.projects, expiresAt:nextSummaryCache.expiresAt};
      writeSessionCache(PROJECT_SUMMARY_SESSION_CACHE_KEY, nextSummaryCache);
      writeSessionCache(PROJECTS_SESSION_CACHE_KEY, projectsCache);
      // The local timestamp moves the row to the top now; the lists use this patched copy.
      notifyProjectMetadata();
    }
  }
  else {
    // No baseline exists to prove that a pending aggregate is unaffected.
    summaryMutationRevision++; summaryInFlight=null; projectsInFlight=null;
  }
  return result;
}

export async function getPostSaveJobStatus(
  sttmId: string,
  jobId: string,
): Promise<STTMPostSaveJobStatus> {
  return getApiData<STTMPostSaveJobStatus>(API_ROUTES.sttms.postSaveJob(sttmId, jobId));
}

export async function publishSttm(
  sttmId: string,
  payload: STTMPublishPayload,
  config?: AxiosRequestConfig,
): Promise<JsonRecord> {
  const result = await postEnvelopeData<JsonRecord>(
    API_ROUTES.sttms.publish(sttmId),
    buildApiEnvelope("sttms.publish", payload, { sttm_id: sttmId }),
    config,
  );
  invalidateProjectSummaries();
  invalidateMappingDetail(sttmId);
  return result;
}

onCacheIdentityChange(invalidateProjectMetadataCache);
