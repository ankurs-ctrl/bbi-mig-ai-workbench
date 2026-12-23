import { onScreenShown, screenShownBefore } from "@/services/screen-history";
import { cacheScope, onCacheIdentityChange } from "@/services/session-cache-scope";
import type { ProjectsView } from "./ProjectsHeader";

/**
 * How the Projects screen looked when a project was opened from it: search, view,
 * page, rows per page and scroll position. Going back from that project's screen
 * shows it the same way. Arriving from any other screen starts it afresh.
 * (The projects themselves come from the shared workbench data.)
 */
export type ProjectsScreenMemory = {
  scope: string | null;
  view: ProjectsView;
  searchQuery: string;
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
