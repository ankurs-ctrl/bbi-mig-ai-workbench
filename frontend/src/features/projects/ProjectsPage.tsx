"use client";
/* eslint-disable react-hooks/set-state-in-effect -- The saved view and a page past the end are applied after render. */
import { AiaBox, AiaLoadingOverlay } from '@/components/ui';
import { MODAL_ABOVE_AI_CHAT_Z_INDEX } from "@/features/ai-agent/ai-chat-layout-constants";

import { useEffect, useMemo, useState } from "react";

import { useRouter } from "next/navigation";
import NewProjectModal from "./new-project-modal";
import ProjectCard from "./project-card";
import { projectsScreenToRestore, rememberProjectsScreen } from "./projects-screen-memory";
import ProjectsHeader, { type ProjectsView } from "./ProjectsHeader";
import ProjectsTable from "./projects-table";
import ProjectsSummaryFooter, { ProjectsSummaryCounts } from "./projects-summary-footer";
import { type ProjectItem } from "./projects-data";
import { buildProjectsSummary, projectMatchesSearch } from "./project-utils";
import { PROJECT_CARD_WIDTH } from "./projects-ui-styles";
import { PROJECT_COLOR_OPTIONS } from "./project-color-options";
import {
  createProjectFromTemplate,
  invalidateProjectSummaries,
  rememberOpenedProject,
  projectRecordToItem,
} from "@/services/projectService";
import {
  isProjectDataLoaded,
  loadProjectData,
  useAllFirmValues,
  useWorkbenchSummary,
} from "@/services/workbench-data";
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
  // Back from a project's screen: show this screen as it was left.
  const [restored] = useState(() => projectsScreenToRestore());
  // Every project comes from the workbench data loaded at sign-in; search and pages
  // are worked out here, so they ask the server nothing.
  const { summary, isLoading: isLoadingProjects, failed: loadFailed } = useWorkbenchSummary();
  const firmValues = useAllFirmValues().byProject;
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

  const [searchQuery, setSearchQuery] = useState(restored?.searchQuery ?? "");
  const [page, setPage] = useState(restored?.page ?? 0);
  const [rowsPerPage, setRowsPerPage] = useState(restored?.rowsPerPage ?? 50);
  const trimmedQuery = searchQuery.trim();

  // A project's firm value count is its loaded firm values list, so a change made in
  // its Firm Values tab shows here at once.
  const records = useMemo(
    () =>
      (summary?.projects ?? []).map((record) => ({
        record,
        firmValueCount: firmValues
          ? firmValues.get(String(record.project_id))?.length ?? 0
          : record.firm_value_count ?? 0,
      })),
    [summary, firmValues],
  );
  const projects = useMemo<ProjectItem[]>(
    () => records.map(({ record, firmValueCount }) => ({ ...projectRecordToItem(record), firmValueCount })),
    [records],
  );
  const matches = useMemo(
    () =>
      trimmedQuery
        ? projects.filter((_, index) =>
            projectMatchesSearch(records[index].record, records[index].firmValueCount, trimmedQuery),
          )
        : projects,
    [projects, records, trimmedQuery],
  );
  // The table shows one page; the grid shows every match.
  const visibleProjects = useMemo(
    () => (view === "table" ? matches.slice(page * rowsPerPage, (page + 1) * rowsPerPage) : matches),
    [matches, view, page, rowsPerPage],
  );
  const totalCount = matches.length;
  // The footer counts every matching project, whatever page is shown.
  const summaryCounts = useMemo(() => buildProjectsSummary(matches), [matches]);

  // A page past the end (projects were removed, or fewer matches): go to the last page.
  useEffect(() => {
    if (page > 0 && page * rowsPerPage >= totalCount && totalCount > 0) {
      setPage(Math.max(0, Math.ceil(totalCount / rowsPerPage) - 1));
    }
  }, [page, rowsPerPage, totalCount]);

  // Opening a project shows its screen at once once the firm values and SQL uploads have
  // loaded (they load with the projects at sign-in); just after sign-in it waits for them.
  const [openingProjectId, setOpeningProjectId] = useState<string | null>(null);
  const openProject = (project: ProjectItem) => {
    if (openingProjectId) return;
    // Remember this screen as it is now, to show it again on the way back.
    rememberProjectsScreen({
      view,
      searchQuery,
      page,
      rowsPerPage,
      pageScrollTop: document.querySelector("[data-projects-scroll]")?.scrollTop ?? 0,
      tableScrollTop: document.querySelector('[data-testid="projects-table"] .MuiTableContainer-root')?.scrollTop ?? 0,
    });
    const open = () => {
      // Kept for this browser tab, so a reload of the project screen still has its header.
      rememberOpenedProject(project.id);
      router.push(`/projects/${encodeURIComponent(project.id)}`);
    };
    if (isProjectDataLoaded()) {
      open();
      return;
    }
    setOpeningProjectId(project.id);
    void loadProjectData().then(open);
  };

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
      // The lists load again in the background; the new project's screen waits for them.
      router.push(`/projects/${encodeURIComponent(result.project.project_id)}`);
    } catch (error) {
      // The project may have been created anyway: load the lists again.
      invalidateProjectSummaries();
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
            onSearchChange={(value) => {
              setSearchQuery(value);
              setPage(0);
            }}
            isSearching={false}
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
              isLoading={false}
              onOpen={openProject}
              summary={
                <ProjectsSummaryCounts
                  projectCount={summaryCounts.projectCount}
                  totalMappings={summaryCounts.totalMappings}
                  complete={summaryCounts.complete}
                  inProgress={summaryCounts.inProgress}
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
                {loadFailed
                  ? "Projects could not be loaded. Use the Refresh button at the top to try again."
                  : trimmedQuery
                    ? `No projects match "${trimmedQuery}".`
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
            projectCount={summaryCounts.projectCount}
            totalMappings={summaryCounts.totalMappings}
            complete={summaryCounts.complete}
            inProgress={summaryCounts.inProgress}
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
