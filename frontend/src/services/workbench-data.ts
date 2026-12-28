import { useEffect, useSyncExternalStore } from "react";
import { resolveApiBaseUrl } from "@/api/axiosInstance";
import { API_ROUTES } from "@/api/routes";
import {
  getAllProjectsSummary,
  getCachedProjectsSummary,
  listAllProjectAttributes,
  listProjectAttributes,
  onProjectAttributesWritten,
  onProjectSummariesStale,
  subscribeProjectMetadata,
  takeProjectsSummaryKeptForRefresh,
  type ProjectAttributeRecord,
  type ProjectsSummary,
} from "@/services/projectService";
import { cacheScope, onCacheIdentityChange } from "@/services/session-cache-scope";
import { STTM_PROJECT_ATTRIBUTES_CHANGED_EVENT } from "@/features/sttm/mapping/project-attribute-utils";

/**
 * The workbench's shared data, loaded once after sign-in with three requests, whatever
 * screen or project is open:
 * - every project and mapping (the projects summary);
 * - every project's firm values;
 * - every project's SQL uploads (the signed-in user's).
 *
 * The Dashboard, Projects, Mappings and project screens read it from here. They pick
 * a project's rows, search, filter, sort and page in the browser, so moving between
 * screens, projects and tabs asks the server nothing.
 *
 * It is read again only:
 * - on the header's Refresh button (the page reloads, so everything loads afresh);
 * - when the signed-in user changes;
 * - after the user's own change, for just the part that changed (the projects summary
 *   after a project or mapping is created, published or restored; one project's firm
 *   values after they are edited; one project's SQL uploads after an upload).
 */

export type SavedSqlUpload = { request_id: string; filename: string; created_at: string };
export type ProjectSqlUpload = SavedSqlUpload & { project_id: string };
export type LoadStatus = "idle" | "loading" | "ready" | "failed";
export type Loaded<T> = { status: LoadStatus; data?: T };

type WorkbenchData = {
  summary: ProjectsSummary | null;
  summaryStatus: LoadStatus;
  /** Firm values of every project. */
  firmValues: Loaded<ProjectAttributeRecord[]>;
  /** SQL uploads of every project. */
  sqlUploads: Loaded<ProjectSqlUpload[]>;
};

const NOT_LOADED: Loaded<never> = { status: "idle" };
const EMPTY: WorkbenchData = { summary: null, summaryStatus: "idle", firmValues: NOT_LOADED, sqlUploads: NOT_LOADED };
const NONE: never[] = [];

let data = EMPTY;
let startedScope: string | null = null;
// Bumped when the signed-in user changes; answers for an earlier user are dropped.
let generation = 0;
const listeners = new Set<() => void>();

function update(patch: Partial<WorkbenchData>) {
  data = { ...data, ...patch };
  listeners.forEach((listener) => {
    try {
      listener();
    } catch {
      /* One screen cannot break the others. */
    }
  });
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The signed-in user's SQL uploads: one project's, or every project's with "all". */
async function fetchSqlUploads(projectId: string): Promise<ProjectSqlUpload[]> {
  const query = new URLSearchParams({ project_id: projectId, sttm_id: "" });
  const response = await fetch(`${resolveApiBaseUrl()}${API_ROUTES.upload.sql}/saved?${query}`, {
    signal: AbortSignal.timeout(30000),
    cache: "no-store",
  });
  if (!response.ok) throw new Error("Saved uploads unavailable");
  const result = await response.json();
  const uploads: Array<SavedSqlUpload & { project_id?: string }> = Array.isArray(result.uploads) ? result.uploads : [];
  return uploads.map((upload) => ({ ...upload, project_id: String(upload.project_id ?? projectId) }));
}

// Rows grouped by project, worked out once per loaded list.
const groupedLists = new WeakMap<object, ReadonlyMap<string, unknown[]>>();
function byProject<T extends { project_id: string }>(rows: T[]): ReadonlyMap<string, T[]> {
  const known = groupedLists.get(rows);
  if (known) return known as ReadonlyMap<string, T[]>;
  const grouped = new Map<string, T[]>();
  for (const row of rows) {
    const id = String(row.project_id);
    const list = grouped.get(id);
    if (list) list.push(row);
    else grouped.set(id, [row]);
  }
  groupedLists.set(rows, grouped);
  return grouped;
}

/**
 * One list holding every project's rows (firm values or SQL uploads). It loads whole at
 * sign-in; after a change in one project, only that project's rows are read again.
 */
function allProjectsList<T extends { project_id: string }>(
  key: "firmValues" | "sqlUploads",
  fetchAll: () => Promise<T[]>,
  fetchProject: (projectId: string) => Promise<T[]>,
) {
  const read = () => data[key] as unknown as Loaded<T[]>;
  const write = (value: Loaded<T[]>) => update({ [key]: value } as Partial<WorkbenchData>);
  const withProject = (projectId: string, rows: T[]) => [
    ...(read().data ?? []).filter((row) => String(row.project_id) !== projectId),
    ...rows,
  ];

  let running: Promise<void> | null = null;
  // Asked again while loading: load once more when it finishes, so no change is missed.
  let again = false;

  function loadAll(): Promise<void> {
    if (running) {
      again = true;
      return running;
    }
    const gen = generation;
    const run: Promise<void> = (async () => {
      do {
        again = false;
        write({ status: "loading", data: read().data });
        try {
          const rows = await fetchAll();
          if (gen !== generation) return;
          write({ status: "ready", data: rows });
        } catch {
          if (gen !== generation) return;
          write({ status: "failed", data: read().data });
        }
      } while (again && gen === generation);
    })().finally(() => {
      if (running === run) running = null;
    });
    running = run;
    return run;
  }

  const projectRuns = new Map<string, Promise<void>>();
  const projectAgain = new Set<string>();

  function reloadProject(projectId: string): Promise<void> {
    // Nothing loaded yet: load everything instead.
    if (running || !read().data) return loadAll();
    const current = projectRuns.get(projectId);
    if (current) {
      projectAgain.add(projectId);
      return current;
    }
    const gen = generation;
    const run: Promise<void> = (async () => {
      do {
        projectAgain.delete(projectId);
        try {
          const rows = await fetchProject(projectId);
          if (gen !== generation) return;
          write({ status: read().status, data: withProject(projectId, rows) });
        } catch {
          /* The rows shown stay; the next change or Refresh reads them again. */
        }
      } while (projectAgain.has(projectId) && gen === generation);
    })().finally(() => {
      if (projectRuns.get(projectId) === run) projectRuns.delete(projectId);
    });
    projectRuns.set(projectId, run);
    return run;
  }

  return {
    loadAll,
    reloadProject,
    /** Resolves once the list has loaded (or failed). */
    whenLoaded(): Promise<void> {
      if (running) return running;
      return read().data ? Promise.resolve() : loadAll();
    },
    /** A change the screen already made on the server, shown straight away. */
    setProject(projectId: string, rows: T[]) {
      write({ status: read().status, data: withProject(projectId, rows) });
    },
    reset() {
      running = null;
      again = false;
      projectRuns.clear();
      projectAgain.clear();
    },
  };
}

const firmValuesList = allProjectsList<ProjectAttributeRecord>(
  "firmValues",
  listAllProjectAttributes,
  (projectId) => listProjectAttributes(projectId, undefined, { bypassCache: true }),
);
const sqlUploadsList = allProjectsList<ProjectSqlUpload>("sqlUploads", () => fetchSqlUploads("all"), fetchSqlUploads);

let summaryRun: Promise<void> | null = null;
let summaryQueued = false;
const SUMMARY_LOAD_ATTEMPTS = 4;
const SUMMARY_RETRY_DELAY_MS = 3000;

/** Loads every project and mapping again (one request). */
export function reloadWorkbenchSummary(): Promise<void> {
  summaryQueued = true;
  if (summaryRun) return summaryRun;
  const gen = generation;
  const run: Promise<void> = (async () => {
    let attempts = 0;
    let failed = false;
    while (summaryQueued && gen === generation && attempts < SUMMARY_LOAD_ATTEMPTS) {
      summaryQueued = false;
      attempts += 1;
      update({ summaryStatus: "loading" });
      try {
        const summary = await getAllProjectsSummary(true);
        if (gen !== generation) return;
        failed = false;
        update({ summary, summaryStatus: "ready" });
      } catch (error) {
        failed = true;
        if (gen !== generation) return;
        // A change made while it loaded discards that answer; ask once more.
        // A slow or busy server (often right after a long publish) gets another
        // try after a short pause, so one failed answer never leaves the lists empty.
        if (error instanceof Error && /changed during/i.test(error.message)) {
          summaryQueued = true;
        } else if (attempts < SUMMARY_LOAD_ATTEMPTS) {
          await new Promise((resolve) => setTimeout(resolve, SUMMARY_RETRY_DELAY_MS * attempts));
          summaryQueued = true;
        }
      }
    }
    if (gen === generation && failed) update({ summaryStatus: "failed", summary: getCachedProjectsSummary() ?? data.summary });
  })().finally(() => {
    if (summaryRun !== run) return;
    summaryRun = null;
    // Asked again just as the last load finished.
    if (summaryQueued && gen === generation) void reloadWorkbenchSummary();
  });
  summaryRun = run;
  return run;
}

/** Starts loading the workbench data once per signed-in user. Safe to call often. */
export function startWorkbenchData() {
  const scope = cacheScope();
  if (!scope || startedScope === scope) return;
  startedScope = scope;
  // After a browser reload, show the copy this tab kept while the latest loads.
  // After the header Refresh, the lists that were on screen stay until the fresh copy arrives.
  const kept = takeProjectsSummaryKeptForRefresh() ?? getCachedProjectsSummary();
  if (kept) update({ summary: kept });
  void reloadWorkbenchSummary();
  void firmValuesList.loadAll();
  void sqlUploadsList.loadAll();
}

onCacheIdentityChange(() => {
  generation += 1;
  startedScope = null;
  summaryQueued = false;
  summaryRun = null;
  firmValuesList.reset();
  sqlUploadsList.reset();
  data = EMPTY;
  update({});
  if (cacheScope()) queueMicrotask(startWorkbenchData);
});

// Local changes to the lists (autosave, removal, a finished load) are shown at once.
subscribeProjectMetadata(() => {
  const summary = getCachedProjectsSummary();
  if (summary && summary !== data.summary) update({ summary });
});

// The user created, published or restored a project or mapping.
onProjectSummariesStale(() => {
  if (startedScope) void reloadWorkbenchSummary();
});

// Firm values changed (here or in the mapping builder): read that project's firm
// values again once the burst of changes is over.
const firmValueTimers = new Map<string, ReturnType<typeof setTimeout>>();
function firmValuesChanged(projectId: string) {
  if (!projectId) return;
  clearTimeout(firmValueTimers.get(projectId));
  firmValueTimers.set(
    projectId,
    setTimeout(() => {
      firmValueTimers.delete(projectId);
      if (startedScope) void firmValuesList.reloadProject(projectId);
    }, 300),
  );
}
onProjectAttributesWritten(firmValuesChanged);
if (typeof window !== "undefined") {
  window.addEventListener(STTM_PROJECT_ATTRIBUTES_CHANGED_EVENT, (event) => {
    const projectId = (event as CustomEvent<{ projectId?: string }>).detail?.projectId;
    if (projectId) firmValuesChanged(projectId);
  });
}

/** The project's firm values, after the screen changed them on the server. */
export function setProjectFirmValues(projectId: string, records: ProjectAttributeRecord[]) {
  firmValuesList.setProject(projectId, records);
}

/** Retry: loads every firm value if that failed, otherwise this project's again. */
export function reloadProjectFirmValues(projectId: string): Promise<void> {
  return firmValuesList.reloadProject(projectId);
}

/** Called after a SQL file was uploaded to the project (and for Retry). */
export function reloadProjectSqlUploads(projectId: string): Promise<void> {
  return sqlUploadsList.reloadProject(projectId);
}

/** Resolves once every project's firm values and SQL uploads have loaded (or failed). */
export async function loadProjectData(): Promise<void> {
  await Promise.allSettled([firmValuesList.whenLoaded(), sqlUploadsList.whenLoaded()]);
}

export function isProjectDataLoaded(): boolean {
  return Boolean(data.firmValues.data && data.sqlUploads.data);
}

function useWorkbenchData(): WorkbenchData {
  const current = useSyncExternalStore(subscribe, () => data, () => EMPTY);
  useEffect(() => {
    startWorkbenchData();
  }, []);
  return current;
}

/** Every project and mapping. `summary` is null only until the first load finishes. */
export function useWorkbenchSummary() {
  const { summary, summaryStatus } = useWorkbenchData();
  return {
    summary,
    /** True until there is anything to show. */
    isLoading: !summary && summaryStatus !== "failed",
    /** True while the lists load again (after the user's own change). */
    isReloading: summaryStatus === "loading",
    failed: !summary && summaryStatus === "failed",
    /** Loading again failed; the lists shown are the earlier copy. */
    refreshFailed: Boolean(summary) && summaryStatus === "failed",
  };
}

function forProject<T extends { project_id: string }>(part: Loaded<T[]>, projectId: string): Loaded<T[]> {
  if (!part.data) return part.status === "idle" ? NOT_LOADED : { status: part.status };
  return { status: part.status, data: byProject(part.data).get(String(projectId)) ?? NONE };
}

/** One project's firm values, picked from every project's list. */
export function useProjectFirmValues(projectId: string): Loaded<ProjectAttributeRecord[]> {
  return forProject(useWorkbenchData().firmValues, projectId);
}

/** One project's SQL uploads, picked from every project's list. */
export function useProjectSqlUploads(projectId: string): Loaded<ProjectSqlUpload[]> {
  return forProject(useWorkbenchData().sqlUploads, projectId);
}

/** Every project's firm values: the whole list and grouped by project id (null until loaded). */
export function useAllFirmValues() {
  const part = useWorkbenchData().firmValues;
  return {
    status: part.status,
    all: part.data ?? null,
    byProject: part.data ? byProject(part.data) : null,
  };
}
