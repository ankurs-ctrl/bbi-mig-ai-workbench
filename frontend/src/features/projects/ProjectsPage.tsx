"use client";
/* eslint-disable react-hooks/set-state-in-effect -- Project loading state follows the remote request lifecycle. */
import { AiaBox, AiaLoadingOverlay } from '@/components/ui';
import { MODAL_ABOVE_AI_CHAT_Z_INDEX } from "@/features/ai-agent/ai-chat-layout-constants";

import { useEffect, useMemo, useRef, useState } from "react";

import { useRouter } from "next/navigation";
import NewProjectModal from "./new-project-modal";
import ProjectCard from "./project-card";
import { loadProjectForOpening } from "./project-open-data";
import { projectsScreenToRestore, rememberProjectsScreen } from "./projects-screen-memory";
import ProjectsHeader, { type ProjectsView } from "./ProjectsHeader";
import ProjectsTable from "./projects-table";
import ProjectsSummaryFooter, { ProjectsSummaryCounts } from "./projects-summary-footer";
import { type ProjectItem } from "./projects-data";
import { buildProjectsSummary } from "./project-utils";
import { PROJECT_CARD_WIDTH } from "./projects-ui-styles";
import { PROJECT_COLOR_OPTIONS } from "./project-color-options";
import {
  createProjectFromTemplate,
  invalidateProjectSummaries,
  getAllProjectsSummary,
  getProjectsPage,
  rememberOpenedProject,
  rememberProjectRecords,
  type ProjectsSummaryTotals,
  subscribeProjectMetadata,
  getCachedProjectsSummary,
  projectRecordToItem,
} from "@/services/projectService";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";

const VIEW_STORAGE_KEY = "aia-projects-view";

function readSavedView(): ProjectsView {
  try {
    return window.localStorage.getItem(VIEW_STORAGE_KEY) === "grid" ? "grid" : "table";
  } catch {
    return "table";
  }
}

export default function ProjectsPage() {
  const router = useRouter();
  // Back from a project's screen: show this screen exactly as it was left, with no request.
  const [restored] = useState(() => projectsScreenToRestore());
  const [initialSummary] = useState(() => getCachedProjectsSummary());
  const [projects, setProjects] = useState<ProjectItem[]>(() => {
    if (restored) return restored.projects;
    rememberProjectRecords(initialSummary?.projects ?? []);
    return (initialSummary?.projects ?? []).map(projectRecordToItem);
  });
  const [isLoadingProjects, setIsLoadingProjects] = useState(!initialSummary && !restored);
  const [isNewProjectOpen, setIsNewProjectOpen] = useState(false);
  const [view, setView] = useState<ProjectsView>(restored?.view ?? "table");

  // Read the remembered view after mount so the server and client render the same first frame.
  useEffect(() => setView(readSavedView()), []);

  const changeView = (next: ProjectsView) => {
    setView(next);
    try {
      window.localStorage.setItem(VIEW_STORAGE_KEY, next);
    } catch {
      // The choice just isn't remembered.
    }
  };

  // Search and the list view's pages come from the server (the projects summary API with query params).
  const [searchQuery, setSearchQuery] = useState(restored?.searchQuery ?? "");
  const [debouncedQuery, setDebouncedQuery] = useState(restored?.debouncedQuery ?? "");
  const [page, setPage] = useState(restored?.page ?? 0);
  const [rowsPerPage, setRowsPerPage] = useState(restored?.rowsPerPage ?? 50);
  const [serverResult, setServerResult] = useState<{
    key: string;
    items: ProjectItem[];
    total: number;
    totals: ProjectsSummaryTotals;
  } | null>(restored?.serverResult ?? null);
  // The restored page is already on screen; it is not asked for again.
  const restoredPageKey = useRef(restored?.serverResult?.key);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const trimmedQuery = searchQuery.trim();

  // Wait until typing pauses before asking the server; a new search starts on page 1.
  useEffect(() => {
    if (trimmedQuery === debouncedQuery) return;
    const timer = window.setTimeout(() => {
      setDebouncedQuery(trimmedQuery);
      setPage(0);
    }, trimmedQuery ? 300 : 0);
    return () => window.clearTimeout(timer);
  }, [trimmedQuery, debouncedQuery]);

  // List view: one page per request. Grid view: every match, or the cached full list when not searching.
  const serverParams = useMemo(() => {
    if (view === "table") {
      return { q: debouncedQuery, offset: page * rowsPerPage, limit: rowsPerPage };
    }
    return debouncedQuery ? { q: debouncedQuery } : null;
  }, [view, debouncedQuery, page, rowsPerPage]);

  // Loading means the rows on screen are not yet the answer for the current search/page.
  const paramsKey = serverParams ? JSON.stringify(serverParams) : null;
  const searchFailed = paramsKey !== null && failedKey === paramsKey;
  const isFetchingPage = paramsKey !== null && serverResult?.key !== paramsKey && !searchFailed;

  useEffect(() => {
    if (!serverParams || !paramsKey) {
      setServerResult(null);
      setFailedKey(null);
      return;
    }
    if (paramsKey === restoredPageKey.current && refreshToken === 0) return;
    restoredPageKey.current = undefined;
    const controller = new AbortController();
    getProjectsPage(serverParams, controller.signal)
      .then((result) => {
        // Rows removed from the last page: step back to a page that still exists.
        if (result.projects.length === 0 && result.total > 0 && (serverParams.offset ?? 0) > 0) {
          setPage(Math.max(0, Math.ceil(result.total / rowsPerPage) - 1));
          return;
        }
        setServerResult({
          key: paramsKey,
          items: result.projects.map(projectRecordToItem),
          total: result.total,
          totals: result.totals,
        });
        setFailedKey(null);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailedKey(paramsKey);
      });
    return () => controller.abort();
  }, [serverParams, paramsKey, refreshToken, rowsPerPage]);

  const isSearching = Boolean(trimmedQuery) && (trimmedQuery !== debouncedQuery || isFetchingPage);
  // Until the first server page arrives, show the cached list so the screen is never blank.
  const useLocal = !serverParams || (!serverResult && !debouncedQuery);
  const visibleProjects = useMemo(() => {
    if (searchFailed) return [];
    if (!useLocal) return serverResult?.items ?? [];
    return view === "table" ? projects.slice(page * rowsPerPage, (page + 1) * rowsPerPage) : projects;
  }, [searchFailed, useLocal, serverResult, projects, view, page, rowsPerPage]);
  const totalCount = searchFailed ? 0 : useLocal ? projects.length : serverResult?.total ?? 0;
  const summary = useMemo(() => {
    // Without a search the footer counts every project, as the grid does, so the
    // page and rows per page never change it. A search shows the totals over all matches.
    if (!useLocal && serverResult && debouncedQuery) {
      return {
        projectCount: serverResult.totals.project_count,
        totalMappings: serverResult.totals.total_mappings,
        complete: serverResult.totals.complete,
        inProgress: serverResult.totals.in_progress,
      };
    }
    return buildProjectsSummary(projects);
  }, [useLocal, serverResult, debouncedQuery, projects]);

  // Opening a project first loads its mappings, firm values and SQL uploads together,
  // so the project screen and its tabs show them at once, without loading again.
  const [openingProjectId, setOpeningProjectId] = useState<string | null>(null);
  const openProject = (project: ProjectItem) => {
    if (openingProjectId) return;
    // Remember this screen as it is now, to show it again on the way back.
    rememberProjectsScreen({
      view,
      projects,
      serverResult,
      searchQuery,
      debouncedQuery,
      page,
      rowsPerPage,
      pageScrollTop: document.querySelector("[data-projects-scroll]")?.scrollTop ?? 0,
      tableScrollTop: document.querySelector('[data-testid="projects-table"] .MuiTableContainer-root')?.scrollTop ?? 0,
    });
    setOpeningProjectId(project.id);
    void loadProjectForOpening(project.id).then(() => {
      // The project screen shows this project's header straight away from what this screen loaded.
      rememberOpenedProject(project.id);
      router.push(`/projects/${encodeURIComponent(project.id)}`);
    });
  };

  useEffect(() => {
    let cancelled = false;
    setIsLoadingProjects(!initialSummary && !restored);

    const unsubscribe = subscribeProjectMetadata(() => {
      const summary = getCachedProjectsSummary();
      if (!cancelled && summary) setProjects(summary.projects.map(projectRecordToItem));
      // Archive/delete/create: read the current server page again.
      if (!cancelled) setRefreshToken((value) => value + 1);
    });
    // Coming back from a project: the remembered list is shown and nothing is asked.
    if (restored) {
      return () => {
        cancelled = true; unsubscribe();
      };
    }
    getAllProjectsSummary()
      .then(({ projects: records }) => {
        if (cancelled) {
          return;
        }
        setProjects(records.map(projectRecordToItem));
      })
      .catch((error) => {
        if (process.env.NODE_ENV === "development") {
          console.warn("Project metadata is unavailable; showing no saved projects.", error);
        }
        if (!cancelled) {
          setProjects([]);
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoadingProjects(false);
      });

    return () => {
      cancelled = true; unsubscribe();
    };
  }, [initialSummary, restored]);

  // Back from a project: return to where the list was scrolled.
  useEffect(() => {
    if (!restored) return;
    const frame = window.requestAnimationFrame(() => {
      const pageScroller = document.querySelector("[data-projects-scroll]");
      const tableScroller = document.querySelector('[data-testid="projects-table"] .MuiTableContainer-root');
      if (pageScroller) pageScroller.scrollTop = restored.pageScrollTop;
      if (tableScroller) tableScroller.scrollTop = restored.tableScrollTop;
    });
    return () => window.cancelAnimationFrame(frame);
  }, [restored]);

  const handleCreateProject = async (project: ProjectItem) => {
    const color = PROJECT_COLOR_OPTIONS.find((option) => option.color === project.themeColor);

    try {
      const result = await createProjectFromTemplate({
        project_name: project.name,
        description: project.description,
        theme_color_id: color?.id,
        domain: project.domain,
        intended_outcome: project.intendedOutcome,
        business_process: project.businessProcess,
        owner: project.owner,
        linked_project_ids: project.linkedProjectIds,
        template_id: project.projectTemplateId || "CRM_MIGRATION",
        source_system_key: project.sourceSystemKey || "OTHER",
        bootstrap_mode: project.bootstrapMode || "AUTO",
        selected_target_tables: project.selectedTargetTables,
        idempotency_key: project.bootstrapIdempotencyKey || `project-${Date.now()}`,
      });
      setProjects((current) => [projectRecordToItem(result.project), ...current]);
      router.push(`/projects/${encodeURIComponent(result.project.project_id)}`);
    } catch (error) {
      invalidateProjectSummaries();
      void getAllProjectsSummary(true).then(result=>setProjects(result.projects.map(projectRecordToItem))).catch(()=>{});
      if (process.env.NODE_ENV === "development") {
        console.warn("Project creation response failed; retry the retained request to recover its committed result.", error);
      }
      throw error;
    }
  };

  return (
    <>
      <AiaBox
        sx={{
          display: "flex",
          position: "relative",
          flex: 1,
          minHeight: 0,
          flexDirection: "column",
          overflow: "hidden",
          bgcolor: "#F7F8FA",
        }}
      >
        <AiaBox
          data-projects-scroll
          sx={{
            flex: 1,
            minHeight: 0,
            // Table view keeps the page still and scrolls inside the table instead.
            ...(view === "table" && totalCount > 0
              ? { display: "flex", flexDirection: "column", overflowY: "hidden" }
              : { overflowY: "auto" }),
            px: { xs: 2.5, md: 3.5 },
            py: 2.5,
          }}
        >
          <ProjectsHeader
            view={view}
            onViewChange={changeView}
            onNewProject={() => setIsNewProjectOpen(true)}
            searchQuery={searchQuery}
            onSearchChange={setSearchQuery}
            isSearching={isSearching}
          />

          {view === "table" && totalCount > 0 ? (
            <ProjectsTable
              projects={visibleProjects}
              total={totalCount}
              page={page}
              rowsPerPage={rowsPerPage}
              onPageChange={setPage}
              onRowsPerPageChange={(size) => {
                setRowsPerPage(size);
                setPage(0);
              }}
              isLoading={isFetchingPage}
              onOpen={openProject}
              summary={
                <ProjectsSummaryCounts
                  projectCount={summary.projectCount}
                  totalMappings={summary.totalMappings}
                  complete={summary.complete}
                  inProgress={summary.inProgress}
                />
              }
            />
          ) : (
          <AiaBox
            data-tour={TOUR_TARGETS.projectsGrid}
            sx={{
              mt: 2.5,
              display: "flex",
              flexWrap: "wrap",
              justifyContent: "center",
              gap: 2,
              pb: 2,
            }}
          >
            {visibleProjects.length === 0 ? (
              <AiaBox
                sx={{
                  width: "100%",
                  border: "1px dashed #D1D5DB",
                  borderRadius: 3,
                  bgcolor: "#FFFFFF",
                  color: "#6B7280",
                  px: 3,
                  py: 6,
                  textAlign: "center",
                  fontSize: 14,
                }}
              >
                {searchFailed
                  ? "Projects could not be searched. Try again."
                  : trimmedQuery
                    ? isSearching
                      ? "Searching projects…"
                      : `No projects match "${trimmedQuery}".`
                    : "No saved projects found. Create a project to start saving STTMs."}
              </AiaBox>
            ) : (
              visibleProjects.map((project, index) => (
                <AiaBox
                  key={project.id}
                  sx={{
                    flex: "0 0 auto",
                    width: { xs: "100%", sm: PROJECT_CARD_WIDTH },
                    maxWidth: { xs: "100%", sm: PROJECT_CARD_WIDTH },
                  }}
                >
                  <ProjectCard
                    project={project}
                    isTourAnchor={index === 0}
                    onClick={() => openProject(project)}
                  />
                </AiaBox>
              ))
            )}
          </AiaBox>
          )}
        </AiaBox>

        {/* The table view shows these counts beside its pagination instead. */}
        {view === "table" && totalCount > 0 ? null : (
          <ProjectsSummaryFooter
            projectCount={summary.projectCount}
            totalMappings={summary.totalMappings}
            complete={summary.complete}
            inProgress={summary.inProgress}
          />
        )}
        <AiaLoadingOverlay blocking zIndex={MODAL_ABOVE_AI_CHAT_Z_INDEX} open={isLoadingProjects} label="Loading projects…" />
        <AiaLoadingOverlay blocking zIndex={MODAL_ABOVE_AI_CHAT_Z_INDEX} open={Boolean(openingProjectId)} label="Opening project…" />
      </AiaBox>

      <NewProjectModal
        open={isNewProjectOpen}
        onClose={() => setIsNewProjectOpen(false)}
        onCreate={handleCreateProject}
        availableProjects={projects}
      />
    </>
  );
}
