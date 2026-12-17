import { subscribeProjectMetadata, type ProjectsSummaryTotals } from "@/services/projectService";
import { onScreenShown, screenShownBefore } from "@/services/screen-history";
import { cacheScope, onCacheIdentityChange } from "@/services/session-cache-scope";
import type { ProjectItem } from "./projects-data";
import type { ProjectsView } from "./ProjectsHeader";

/**
 * What the Projects screen showed when a project was opened from it: the list, the
 * page, search and view, and the scroll position. Going back from that project's
 * screen shows it again as it was, with no request. Arriving from any other screen,
 * or after a project or mapping changed, the Projects screen loads as usual.
 */
export type ProjectsScreenMemory = {
  scope: string | null;
  view: ProjectsView;
  projects: ProjectItem[];
  serverResult: { key: string; items: ProjectItem[]; total: number; totals: ProjectsSummaryTotals } | null;
  searchQuery: string;
  debouncedQuery: string;
  page: number;
  rowsPerPage: number;
  pageScrollTop: number;
  tableScrollTop: number;
};

const PROJECT_VIEW = /^\/projects\/[^/]+$/;
let memory: ProjectsScreenMemory | null = null;

// Kept only while the user is on the project's screen; any other screen ends it.
onScreenShown((path) => {
  if (!PROJECT_VIEW.test(path)) memory = null;
});
// A project or mapping changed: the remembered list may be out of date.
subscribeProjectMetadata(() => {
  memory = null;
});
onCacheIdentityChange(() => {
  memory = null;
});

export function rememberProjectsScreen(state: Omit<ProjectsScreenMemory, "scope">): void {
  memory = { ...state, scope: cacheScope() };
}

/** The remembered screen, when the user is coming back to it from a project's screen. */
export function projectsScreenToRestore(): ProjectsScreenMemory | null {
  const cameFrom = screenShownBefore();
  if (!memory || !cameFrom || !PROJECT_VIEW.test(cameFrom) || memory.scope !== cacheScope()) return null;
  return memory;
}
