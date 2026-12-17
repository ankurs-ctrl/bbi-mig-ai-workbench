import { resolveApiBaseUrl } from "@/api/axiosInstance";
import { API_ROUTES } from "@/api/routes";
import {
  getMappingsPage,
  listProjectAttributes,
  type MappingsPage,
  type ProjectAttributeRecord,
} from "@/services/projectService";
import { cacheScope, onCacheIdentityChange } from "@/services/session-cache-scope";
import { MAPPINGS_DEFAULT_ROWS_PER_PAGE } from "@/features/mappings/use-mappings-page";

/**
 * Data of the project being viewed. Opening a project from the Projects screen loads
 * all three tabs first, so the project screen and its tabs show them without asking
 * the server again. A tab loaded on the project screen is kept too, so switching back
 * to it makes no request. Each visit starts afresh: every open loads the latest data,
 * and what an earlier visit loaded is never shown.
 */

export type SavedSqlUpload = { request_id: string; filename: string; created_at: string };

type OpenedProjectData = {
  /** First page of mappings with no search, filter or sort. */
  mappings?: MappingsPage;
  firmValues?: ProjectAttributeRecord[];
  sqlUploads?: SavedSqlUpload[];
};

// The opened screen must use the data within this time, or it loads its own.
const READY_FOR_MS = 15_000;

let opened: { scope: string | null; projectId: string; readyUntil: number; data: OpenedProjectData } | null = null;

onCacheIdentityChange(() => {
  opened = null;
});

/** The SQL files uploaded to a project (the signed-in user's uploads). */
export async function loadProjectSqlUploads(projectId: string, signal?: AbortSignal): Promise<SavedSqlUpload[]> {
  const query = new URLSearchParams({ project_id: projectId, sttm_id: "" });
  const timeout = AbortSignal.timeout(15000);
  const response = await fetch(`${resolveApiBaseUrl()}${API_ROUTES.upload.sql}/saved?${query}`, {
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    cache: "no-store",
  });
  if (!response.ok) throw new Error("Saved uploads unavailable");
  const result = await response.json();
  return Array.isArray(result.uploads) ? result.uploads : [];
}

/**
 * Loads a project's mappings, firm values and SQL uploads together, before its screen
 * opens. A part that fails is left out; its tab then loads it as usual.
 */
export async function loadProjectForOpening(projectId: string): Promise<void> {
  const [mappings, firmValues, sqlUploads] = await Promise.allSettled([
    getMappingsPage(projectId, { limit: MAPPINGS_DEFAULT_ROWS_PER_PAGE }),
    listProjectAttributes(projectId, undefined, { bypassCache: true }),
    loadProjectSqlUploads(projectId),
  ]);
  opened = {
    scope: cacheScope(),
    projectId,
    readyUntil: Date.now() + READY_FOR_MS,
    data: {
      mappings: mappings.status === "fulfilled" ? mappings.value : undefined,
      firmValues: firmValues.status === "fulfilled" ? firmValues.value : undefined,
      sqlUploads: sqlUploads.status === "fulfilled" ? sqlUploads.value : undefined,
    },
  };
}

/**
 * Called as the project screen opens. Keeps the data just loaded for this project by
 * the Projects screen; otherwise starts empty, so each tab loads once on this visit.
 */
export function beginProjectVisit(projectId: string): void {
  const justLoaded =
    opened?.projectId === projectId && opened.scope === cacheScope() && Date.now() < opened.readyUntil;
  if (!justLoaded) opened = { scope: cacheScope(), projectId, readyUntil: 0, data: {} };
}

/** Called as the project screen closes: a later visit loads afresh. */
export function endProjectVisit(projectId: string): void {
  if (opened?.projectId === projectId) opened.readyUntil = 0;
}

export function readOpenedProject<K extends keyof OpenedProjectData>(
  projectId: string,
  part: K,
): OpenedProjectData[K] | undefined {
  return opened?.projectId === projectId && opened.scope === cacheScope() ? opened.data[part] : undefined;
}

export function keepOpenedProject<K extends keyof OpenedProjectData>(
  projectId: string,
  part: K,
  value: OpenedProjectData[K],
): void {
  if (opened?.projectId === projectId && opened.scope === cacheScope()) opened.data[part] = value;
}
