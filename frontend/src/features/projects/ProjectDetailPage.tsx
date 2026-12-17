"use client";
/* eslint-disable react-hooks/set-state-in-effect -- Navigation and pagination state follow external route/filter state. */
import { AiaBox, AiaButton, AiaIconButton, AiaLoadingOverlay, AiaMenu, AiaMenuItem, AiaPaper, AiaTooltip } from '@/components/ui';
import { MODAL_ABOVE_AI_CHAT_Z_INDEX } from "@/features/ai-agent/ai-chat-layout-constants";
import { AiaText } from '@/components/ui/aia-text';
import { useEffect, useState } from "react";
import CircularProgress from "@mui/material/CircularProgress";
import {
  AddRoundedIcon,
  EastRoundedIcon,
  KeyboardArrowDownRoundedIcon,
} from "@/utils/icons";
import { useRouter, useSearchParams } from "next/navigation";
import { Tab, Tabs } from "@mui/material";
import { FirmValuesPanel } from "@/features/attributes/AttributesPage";
import ProjectSqlUploads from "./project-sql-uploads";
import { beginProjectVisit, endProjectVisit, keepOpenedProject, readOpenedProject } from "./project-open-data";
import { AiaSearchbox } from "@/components/ui/aia-searchbox";
import { useAppDispatch, useAppSelector } from "@/store/hooks";
import {
  getAllProjectsSummary,
  getCachedProjectsSummary,
  getRememberedProject,
  subscribeProjectMetadata,
  type ProjectRecord,
} from "@/services/projectService";
import AllMappingsTable from "@/features/mappings/all-mappings-table";
import {
  SORT_OPTIONS,
  STATUS_FILTERS,
  type AllMappingListItem,
  type MappingSortOption,
  type MappingStatusFilter,
} from "@/features/mappings/all-mappings-data";
import { openMappingInBuilder } from "@/features/mappings/load-mapping-workspace";
import {
  clearOpenSttmNavigation,
} from "@/features/sttm/store/sttm-builder-slice";
import NewMappingDialog from "@/features/dashboard/NewMappingDialog";
import MappingsTableFooter from "@/features/mappings/mappings-table-footer";
import { MAPPINGS_DEFAULT_ROWS_PER_PAGE, useMappingsPage } from "@/features/mappings/use-mappings-page";
import {
  MAPPINGS_BORDER_RADIUS,
  MAPPINGS_FONT_SIZE,
  mappingsFilterButtonSx,
} from "@/features/mappings/mappings-ui-styles";
import { SECTION_TITLE_SX, SECONDARY_TEXT_SX } from '@/config/typography-tokens';

const PROJECT_TABS = [
  { value: "mappings", label: "Mappings" },
  { value: "firm-values", label: "Firm Values" },
  { value: "sql-uploads", label: "SQL Uploads" },
] as const;
type ProjectTab = (typeof PROJECT_TABS)[number]["value"];

function tabFromParam(value: string | null): ProjectTab {
  return PROJECT_TABS.find((tab) => tab.value === value)?.value ?? "mappings";
}

type ProjectDetailPageProps = {
  projectId: string;
};

export default function ProjectDetailPage({ projectId }: ProjectDetailPageProps) {
  const router = useRouter();
  const searchParams = useSearchParams();
  // The tab lives in the URL so Back from an opened mapping returns to the same tab.
  const activeTab = tabFromParam(searchParams.get("tab"));
  const changeTab = (tab: ProjectTab) =>
    router.replace(
      tab === "mappings"
        ? `/projects/${encodeURIComponent(projectId)}`
        : `/projects/${encodeURIComponent(projectId)}?tab=${tab}`,
      { scroll: false },
    );
  const dispatch = useAppDispatch();
  const openSttmStatus = useAppSelector((s) => s.sttmBuilder.openSttmStatus);
  const openSttmTargetPage = useAppSelector((s) => s.sttmBuilder.openSttmTargetPage);

  // Header details come from the Projects screen the user came from; no request is needed.
  const [project, setProject] = useState<ProjectRecord | null>(() => getRememberedProject(projectId));
  const [isLoading, setIsLoading] = useState(() => !getRememberedProject(projectId));
  const [mappingsReload, setMappingsReload] = useState(0);
  const [isOpening, setIsOpening] = useState(false);
  const [isNewMappingOpen, setIsNewMappingOpen] = useState(false);
  const [mappingUpload, setMappingUpload] = useState<{
    item: AllMappingListItem;
    mode: "sql" | "excel";
  } | null>(null);
  const [statusFilter, setStatusFilter] = useState<MappingStatusFilter>("all");
  const [sortBy, setSortBy] = useState<MappingSortOption>("latest-first");
  const [searchQuery, setSearchQuery] = useState("");
  const [sortAnchor, setSortAnchor] = useState<null | HTMLElement>(null);
  const [page, setPage] = useState(0);
  const [rowsPerPage, setRowsPerPage] = useState(MAPPINGS_DEFAULT_ROWS_PER_PAGE);

  useEffect(() => {
    dispatch(clearOpenSttmNavigation());
  }, [dispatch]);

  // Tabs reuse what was loaded for this visit: opening the project from the Projects
  // screen loads all three first, and a tab loaded here is kept, so switching tabs
  // asks the server nothing. Leaving the screen ends the visit.
  const [visitedProjectId, setVisitedProjectId] = useState(() => {
    beginProjectVisit(projectId);
    return projectId;
  });
  if (visitedProjectId !== projectId) {
    beginProjectVisit(projectId);
    setVisitedProjectId(projectId);
  }
  useEffect(() => () => endProjectVisit(projectId), [projectId]);

  // Header fallback: opened by link/bookmark without visiting the Projects screen in this tab.
  useEffect(() => {
    let cancelled = false;
    if (!getRememberedProject(projectId)) {
      setIsLoading(true);
      getAllProjectsSummary()
        .then(({ projects }) => {
          if (!cancelled) setProject(projects.find((p) => String(p.project_id) === String(projectId)) ?? null);
        })
        .catch(() => {})
        .finally(() => {
          if (!cancelled) setIsLoading(false);
        });
    }
    // After a mapping or project change elsewhere, refresh the header and the mappings.
    const unsubscribe = subscribeProjectMetadata(() => {
      const latest = getCachedProjectsSummary()?.projects.find((p) => String(p.project_id) === String(projectId));
      if (!cancelled && latest) setProject(latest);
      if (!cancelled) setMappingsReload((value) => value + 1);
    });
    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, [projectId]);

  // The Mappings tab is the first tab, so its first page loads as soon as the screen opens.
  // The server searches, filters, sorts and pages this project's mappings.
  const mappings = useMappingsPage({
    projectId,
    status: statusFilter,
    sort: sortBy,
    search: searchQuery,
    page,
    rowsPerPage,
    setPage,
    reloadToken: mappingsReload,
    fallbackProjectName: project?.project_name ?? "",
    preloaded: readOpenedProject(projectId, "mappings"),
  });
  const mappingsFailed = mappings.failed;
  const filteredSummary = mappings.totals;

  useEffect(() => {
    if (!isOpening) return;
    if (openSttmStatus === "success" && openSttmTargetPage) {
      const targetPage = openSttmTargetPage;
      dispatch(clearOpenSttmNavigation());
      router.push(targetPage);
      setIsOpening(false);
    } else if (openSttmStatus === "error") {
      setIsOpening(false);
    }
  }, [dispatch, isOpening, openSttmStatus, openSttmTargetPage, router]);

  useEffect(() => {
    setPage(0);
  }, [statusFilter, sortBy, searchQuery, rowsPerPage]);

  const selectedSortLabel =
    SORT_OPTIONS.find((option) => option.value === sortBy)?.label ??
    SORT_OPTIONS[0].label;

  const handleOpenMapping = (item: AllMappingListItem) => {
    setIsOpening(true);
    openMappingInBuilder(dispatch, { sttmId: item.id, projectId: item.projectId });
  };

  const coveragePercent = project ? Math.round(project.coverage_percent || 0) : 0;

  // Firm values start from the projects summary; once the tab loads its list, that live count is used.
  const [liveFirmValueCount, setLiveFirmValueCount] = useState<number | null>(null);
  const tabCounts: Record<ProjectTab, number> = {
    // Until this project's mappings arrive, use the count from the Projects screen.
    // With no search or status filter, the server's total is this project's mapping count.
    mappings:
      !mappings.isFirstLoad && !mappings.failed && statusFilter === "all" && !mappings.appliedSearch
        ? mappings.total
        : project?.sttm_count ?? 0,
    "firm-values": liveFirmValueCount ?? project?.firm_value_count ?? 0,
    "sql-uploads": project?.sql_upload_count ?? 0,
  };

  return (
    <AiaBox
      sx={{
        display: "flex",
        flex: 1,
        minHeight: 0,
        minWidth: 0,
        flexDirection: "column",
        overflow: "hidden",
        bgcolor: "#F7F8FA",
      }}
    >
      <AiaBox sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
        <AiaBox className="px-5 py-4">
          {/* Project header: back button, then name with coverage and mapping counts on one line */}
          <AiaBox
            sx={{
              display: "flex",
              alignItems: "flex-start",
              justifyContent: "space-between",
              gap: 2,
              flexWrap: "wrap",
            }}
          >
            <AiaBox sx={{ display: "flex", alignItems: "flex-start", gap: 1, minWidth: 0, flex: 1 }}>
              <AiaBox sx={{ minWidth: 0 }}>
              {isLoading ? (
                <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.5, minHeight: 34 }}>
                    <AiaTooltip title="Back to projects">
                      <AiaIconButton
                        aria-label="Back to projects"
                        size="small"
                        onClick={() => router.push("/projects")}
                        sx={{ ml: -0.75, color: "#64748b", "&:hover": { color: "#334155", bgcolor: "#EEF2F6" } }}
                      >
                        {/* Same arrow as the projects table's Open action, pointing back. */}
                        <EastRoundedIcon fontSize="small" sx={{ transform: "rotate(180deg)" }} />
                      </AiaIconButton>
                    </AiaTooltip>
                  <CircularProgress size={18} />
                  <AiaText sx={{ ...SECONDARY_TEXT_SX }}>Loading project…</AiaText>
                </AiaBox>
              ) : project ? (
                <AiaBox sx={{ display: "grid", gridTemplateColumns: "auto minmax(0, 1fr)", columnGap: 1, alignItems: "center" }}>
                    <AiaTooltip title="Back to projects">
                      <AiaIconButton
                        aria-label="Back to projects"
                        size="small"
                        onClick={() => router.push("/projects")}
                        sx={{ ml: -0.75, color: "#64748b", "&:hover": { color: "#334155", bgcolor: "#EEF2F6" } }}
                      >
                        {/* Same arrow as the projects table's Open action, pointing back. */}
                        <EastRoundedIcon fontSize="small" sx={{ transform: "rotate(180deg)" }} />
                      </AiaIconButton>
                    </AiaTooltip>
                  <AiaBox sx={{ display: "flex", alignItems: "center", flexWrap: "wrap", columnGap: 1.5, rowGap: 0.5 }}>
                    <AiaText sx={{ ...SECTION_TITLE_SX, letterSpacing: "-0.02em" }}>
                      {project.project_name}
                    </AiaText>
                    <AiaBox
                      sx={{
                        px: 1.5,
                        py: 0.4,
                        borderRadius: "999px",
                        bgcolor: "#f0fdf4",
                        border: "1px solid #bbf7d0",
                      }}
                    >
                      <AiaText sx={{ fontSize: 12, fontWeight: 700, color: "#059669", whiteSpace: "nowrap" }}>
                        {coveragePercent}% coverage
                      </AiaText>
                    </AiaBox>
                    <AiaText sx={{ ...SECONDARY_TEXT_SX, fontSize: 13 }}>
                      {project.sttm_count} mapping{project.sttm_count === 1 ? "" : "s"}
                      {project.complete_count > 0 ? ` · ${project.complete_count} complete` : ""}
                      {project.partial_count > 0 ? ` · ${project.partial_count} partial` : ""}
                      {project.draft_count > 0 ? ` · ${project.draft_count} draft` : ""}
                    </AiaText>
                  </AiaBox>
                </AiaBox>
              ) : (
                <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                    <AiaTooltip title="Back to projects">
                      <AiaIconButton
                        aria-label="Back to projects"
                        size="small"
                        onClick={() => router.push("/projects")}
                        sx={{ ml: -0.75, color: "#64748b", "&:hover": { color: "#334155", bgcolor: "#EEF2F6" } }}
                      >
                        {/* Same arrow as the projects table's Open action, pointing back. */}
                        <EastRoundedIcon fontSize="small" sx={{ transform: "rotate(180deg)" }} />
                      </AiaIconButton>
                    </AiaTooltip>
                  <AiaText sx={{ ...SECONDARY_TEXT_SX, lineHeight: "34px" }}>Project not found.</AiaText>
                </AiaBox>
              )}
              </AiaBox>
            </AiaBox>

          </AiaBox>

          <Tabs
            value={activeTab}
            onChange={(_event, tab: ProjectTab) => changeTab(tab)}
            aria-label="Project sections"
            sx={{
              mt: 2,
              minHeight: 42,
              borderBottom: "1px solid #E5E7EB",
              "& .MuiTab-root": { minHeight: 42, textTransform: "none", fontSize: 14, fontWeight: 650, px: 2 },
            }}
          >
            {PROJECT_TABS.map((tab) => (
              <Tab
                key={tab.value}
                value={tab.value}
                id={`project-tab-${tab.value}`}
                label={
                  <AiaBox component="span" sx={{ display: "inline-flex", alignItems: "center", gap: 0.75 }}>
                    {tab.label}
                    {project ? (
                      <AiaBox
                        component="span"
                        data-testid={`project-tab-count-${tab.value}`}
                        sx={{
                          minWidth: 22,
                          px: 0.75,
                          py: 0.125,
                          borderRadius: "999px",
                          fontSize: 12,
                          fontWeight: 700,
                          lineHeight: "18px",
                          textAlign: "center",
                          bgcolor: activeTab === tab.value ? "var(--color-primary)" : "#EEF2F6",
                          color: activeTab === tab.value ? "var(--aia-button-text-color)" : "#475569",
                        }}
                      >
                        {tabCounts[tab.value]}
                      </AiaBox>
                    ) : null}
                  </AiaBox>
                }
              />
            ))}
          </Tabs>

          {activeTab === "firm-values" && project ? (
            <FirmValuesPanel
              embedded
              projectId={projectId}
              projectName={project.project_name}
              onCountChange={setLiveFirmValueCount}
              preloaded={readOpenedProject(projectId, "firmValues")}
              onLoaded={(records) => keepOpenedProject(projectId, "firmValues", records)}
            />
          ) : null}
          {activeTab === "sql-uploads" && project ? (
            <ProjectSqlUploads
              projectId={projectId}
              projectName={project.project_name}
              preloaded={readOpenedProject(projectId, "sqlUploads")}
              onLoaded={(uploads) => keepOpenedProject(projectId, "sqlUploads", uploads)}
            />
          ) : null}

          {/* Filter bar */}
          {activeTab === "mappings" ? (
          <AiaBox className="mt-4 flex flex-wrap items-center gap-2">
            {STATUS_FILTERS.map((filter) => (
              <AiaButton
                key={filter.value}
                onClick={() => setStatusFilter(filter.value)}
                sx={mappingsFilterButtonSx(statusFilter === filter.value)}
              >
                {filter.label}
              </AiaButton>
            ))}

            <AiaButton
              onClick={(event) => setSortAnchor(event.currentTarget)}
              endIcon={<KeyboardArrowDownRoundedIcon sx={{ fontSize: 14 }} />}
              sx={{
                ...mappingsFilterButtonSx(false),
                minWidth: 160,
                justifyContent: "space-between",
              }}
            >
              {selectedSortLabel}
            </AiaButton>

            <AiaMenu
              anchorEl={sortAnchor}
              open={Boolean(sortAnchor)}
              onClose={() => setSortAnchor(null)}
              anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
              transformOrigin={{ vertical: "top", horizontal: "left" }}
            >
              {SORT_OPTIONS.map((option) => (
                <AiaMenuItem
                  key={option.value}
                  selected={sortBy === option.value}
                  onClick={() => {
                    setSortBy(option.value);
                    setSortAnchor(null);
                  }}
                  sx={{ fontSize: MAPPINGS_FONT_SIZE }}
                >
                  {option.label}
                </AiaMenuItem>
              ))}
            </AiaMenu>

            <AiaBox sx={{ width: { xs: "100%", sm: 220 } }}>
              <AiaSearchbox
                value={searchQuery}
                onChange={setSearchQuery}
                placeholder="Search mappings or #no..."
                fullWidth
                sx={{
                  height: 34,
                  borderRadius: MAPPINGS_BORDER_RADIUS,
                  backgroundColor: "#FFFFFF",
                }}
                inputSx={{
                  "& .MuiInputBase-input": {
                    fontSize: MAPPINGS_FONT_SIZE,
                  },
                }}
              />
            </AiaBox>

            <AiaButton
              variant="contained"
              size="medium"
              startIcon={<AddRoundedIcon sx={{ fontSize: 18 }} />}
              onClick={() => setIsNewMappingOpen(true)}
              disabled={!project}
              sx={{ ml: "auto", flexShrink: 0 }}
            >
              New Mapping
            </AiaButton>
          </AiaBox>
          ) : null}
        </AiaBox>

        {activeTab === "mappings" ? (
        <AiaBox className="min-w-0 px-5 pb-5">
          <AiaPaper
            elevation={0}
            sx={{
              border: "1px solid #E5E7EB",
              borderRadius: MAPPINGS_BORDER_RADIUS,
              overflow: "hidden",
              backgroundColor: "#FFFFFF",
            }}
          >
            {mappingsFailed ? (
              <AiaBox sx={{ px: 2, py: 1.25, display: "flex", alignItems: "center", gap: 1.5, color: "#DC2626", fontSize: 13 }}>
                <span>The mappings for this project could not be loaded.</span>
                <AiaButton size="small" variant="outlined" color="error" onClick={() => setMappingsReload((value) => value + 1)}>
                  Retry
                </AiaButton>
              </AiaBox>
            ) : null}
            <AllMappingsTable
              isLoading={mappings.isLoading}
              rows={mappings.rows}
              onOpen={handleOpenMapping}
              onUploadSql={(item) => setMappingUpload({ item, mode: "sql" })}
              onUploadExcel={(item) => setMappingUpload({ item, mode: "excel" })}
            />

            <MappingsTableFooter
              total={filteredSummary.total}
              complete={filteredSummary.complete}
              partial={filteredSummary.partial}
              draft={filteredSummary.draft}
              page={page}
              rowsPerPage={rowsPerPage}
              filteredCount={mappings.total}
              onPageChange={setPage}
              onRowsPerPageChange={setRowsPerPage}
            />
          </AiaPaper>
        </AiaBox>
        ) : null}
      </AiaBox>

      <AiaLoadingOverlay blocking zIndex={MODAL_ABOVE_AI_CHAT_Z_INDEX} open={isLoading} label="Loading project…" />

      {isOpening && (
        <AiaBox
          sx={{
            position: "fixed",
            inset: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            bgcolor: "rgba(0,0,0,0.25)",
            zIndex: 9999,
          }}
        >
          <AiaPaper
            elevation={3}
            sx={{
              p: 3,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              gap: 2,
              borderRadius: 2,
            }}
          >
            <CircularProgress size={28} />
            <AiaText sx={{ fontSize: 14, color: "#374151" }}>
              Opening mapping…
            </AiaText>
          </AiaPaper>
        </AiaBox>
      )}

      <NewMappingDialog
        open={isNewMappingOpen}
        onClose={() => setIsNewMappingOpen(false)}
        projectId={projectId}
      />
      {mappingUpload ? (
        <NewMappingDialog
          open
          onClose={() => setMappingUpload(null)}
          projectId={projectId}
          projectOptions={project ? [{ value: projectId, label: project.project_name }] : []}
          existingSttmId={mappingUpload.item.id}
          fixedTargetTable={mappingUpload.item.qualifiedName === "Target not selected"
            ? undefined
            : mappingUpload.item.qualifiedName}
          logicalTargetKey={mappingUpload.item.logicalTargetKey}
          sourceSystemKey={mappingUpload.item.sourceSystemKey}
          initialMode={mappingUpload.mode}
        />
      ) : null}
    </AiaBox>
  );
}
