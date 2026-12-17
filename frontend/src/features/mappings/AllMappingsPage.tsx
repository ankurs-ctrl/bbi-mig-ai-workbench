"use client";
/* eslint-disable react-hooks/set-state-in-effect -- Navigation completion synchronizes local pending UI state. */
import { AiaBox, AiaButton, AiaMenu, AiaMenuItem, AiaPaper } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';

import { useEffect, useMemo, useState } from "react";
import CircularProgress from "@mui/material/CircularProgress";
import { AddRoundedIcon, KeyboardArrowDownRoundedIcon } from "@/utils/icons";
import NewMappingDialog from "@/features/dashboard/NewMappingDialog";

import { useRouter, useSearchParams } from "next/navigation";
import { AiaSearchbox } from "@/components/ui/aia-searchbox";
import { useAppDispatch, useAppSelector } from "@/store/hooks";
import {
  getCachedProjectsSummary,
  getMappingsPage,
  subscribeProjectMetadata,
} from "@/services/projectService";
import {
  clearOpenSttmNavigation,
} from "@/features/sttm/store/sttm-builder-slice";
import AllMappingsTable from "./all-mappings-table";
import {
  SORT_OPTIONS,
  STATUS_FILTERS,
  resolveStatusFilterFromParam,
  type AllMappingListItem,
  type MappingSortOption,
  type MappingStatusFilter,
} from "./all-mappings-data";
import { openMappingInBuilder } from "./load-mapping-workspace";
import MappingsTableFooter from "./mappings-table-footer";
import { MAPPINGS_DEFAULT_ROWS_PER_PAGE, useMappingsPage } from "./use-mappings-page";
import {
  PROJECT_FILTER_ALL,
  buildMappingsUrl,
  type ProjectFilterOption,
} from "./mappings-project-filter";
import {
  MAPPINGS_BORDER_RADIUS,
  MAPPINGS_FONT_SIZE,
  mappingsFilterButtonSx,
} from "./mappings-ui-styles";
import { SECTION_TITLE_SX, SECONDARY_TEXT_SX } from '@/config/typography-tokens';
import { TOUR_TARGETS } from '@/features/tour/constants/tour-targets';

const DEFAULT_PROJECT_FILTER_OPTIONS: ProjectFilterOption[] = [
  { value: PROJECT_FILTER_ALL, label: "All Projects" },
];

export default function AllMappingsPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const dispatch = useAppDispatch();
  const openSttmStatus = useAppSelector((s) => s.sttmBuilder.openSttmStatus);
  const openSttmTargetPage = useAppSelector((s) => s.sttmBuilder.openSttmTargetPage);
  const [isOpening, setIsOpening] = useState(false);
  const [isNewMappingOpen, setIsNewMappingOpen] = useState(false);
  const [mappingUpload, setMappingUpload] = useState<{
    item: AllMappingListItem;
    mode: "sql" | "excel";
  } | null>(null);
  const [statusFilter, setStatusFilter] = useState<MappingStatusFilter>(() =>
    resolveStatusFilterFromParam(searchParams.get("status")),
  );
  const [projectFilter, setProjectFilter] = useState(() => {
    const projectParam = searchParams.get("project");
    return projectParam && projectParam !== PROJECT_FILTER_ALL
      ? projectParam
      : PROJECT_FILTER_ALL;
  });
  const [sortBy, setSortBy] = useState<MappingSortOption>("latest-first");
  const [searchQuery, setSearchQuery] = useState("");
  const [sortAnchor, setSortAnchor] = useState<null | HTMLElement>(null);
  const [projectAnchor, setProjectAnchor] = useState<null | HTMLElement>(null);
  const [page, setPage] = useState(0);
  const [rowsPerPage, setRowsPerPage] = useState(MAPPINGS_DEFAULT_ROWS_PER_PAGE);
  // Project choices: from the last projects summary until the first page brings the list.
  const [cachedProjects] = useState(() => getCachedProjectsSummary()?.projects ?? []);
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    dispatch(clearOpenSttmNavigation());
  }, [dispatch]);

  // A mapping or project changed elsewhere: load the current page again.
  useEffect(() => subscribeProjectMetadata(() => setReloadToken((value) => value + 1)), []);

  // The server searches, filters, sorts and pages; only the rows on screen are loaded.
  const mappings = useMappingsPage({
    projectId: "all",
    projectFilter,
    status: statusFilter,
    sort: sortBy,
    search: searchQuery,
    page,
    rowsPerPage,
    setPage,
    reloadToken,
  });
  const isLoadingMappings = mappings.isFirstLoad;

  // Completed mappings offered as examples in New Mapping; asked for when the dialog opens.
  const [precedentMappings, setPrecedentMappings] = useState<{ id: string; name: string; projectName: string }[]>([]);
  useEffect(() => {
    if (!isNewMappingOpen) return;
    const controller = new AbortController();
    getMappingsPage("all", { status: "complete", limit: 200 }, controller.signal)
      .then((result) =>
        setPrecedentMappings(
          result.items.map((item) => ({
            id: item.sttm_id,
            name: item.sttm_name || item.target_table || "Target not selected",
            projectName: item.project_name ?? "",
          })),
        ),
      )
      .catch(() => {});
    return () => controller.abort();
  }, [isNewMappingOpen]);
  const filteredSummary = mappings.totals;

  const projectOptions = useMemo<ProjectFilterOption[]>(() => {
    const projects = mappings.projects.length
      ? mappings.projects
      : cachedProjects.map((project) => ({ project_id: project.project_id, project_name: project.project_name }));
    return projects.length
      ? [
          { value: PROJECT_FILTER_ALL, label: "All Projects" },
          ...projects.map((project) => ({ value: project.project_id, label: project.project_name })),
        ]
      : DEFAULT_PROJECT_FILTER_OPTIONS;
  }, [cachedProjects, mappings.projects]);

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

  const selectedSortLabel =
    SORT_OPTIONS.find((option) => option.value === sortBy)?.label ??
    SORT_OPTIONS[0].label;

  const selectedProjectLabel =
    projectOptions.find((option) => option.value === projectFilter)?.label ??
    DEFAULT_PROJECT_FILTER_OPTIONS[0].label;

  const selectedProjectName =
    projectFilter === PROJECT_FILTER_ALL ? undefined : selectedProjectLabel;

  const handleProjectFilterChange = (nextProjectFilter: string) => {
    setProjectFilter(nextProjectFilter);
    setPage(0);
    setProjectAnchor(null);
    router.replace(buildMappingsUrl(nextProjectFilter, statusFilter), { scroll: false });
  };

  const handleStatusFilterChange = (nextStatusFilter: MappingStatusFilter) => {
    setStatusFilter(nextStatusFilter);
    setPage(0);
    router.replace(buildMappingsUrl(projectFilter, nextStatusFilter), { scroll: false });
  };

  const handleOpenMapping = (item: AllMappingListItem) => {
    setIsOpening(true);
    openMappingInBuilder(dispatch, { sttmId: item.id, projectId: item.projectId });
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
          <AiaBox
            data-tour={TOUR_TARGETS.mappingsHeader}
            sx={{
              display: "flex",
              alignItems: "flex-start",
              justifyContent: "space-between",
              gap: 2,
              flexWrap: "wrap",
            }}
          >
            <AiaBox>
              <AiaText sx={{ ...SECTION_TITLE_SX, letterSpacing: "-0.02em" }}>
                All Mappings
              </AiaText>
              <AiaText sx={{ ...SECONDARY_TEXT_SX, mt: 0.5 }}>
                {isLoadingMappings
                  ? "Loading mappings..."
                  : `${filteredSummary.total} mapping${filteredSummary.total === 1 ? "" : "s"}${
                      selectedProjectName ? ` in ${selectedProjectName}` : ""
                    }`}
              </AiaText>
            </AiaBox>

            <AiaButton
              variant="contained"
              size="medium"
              data-tour={TOUR_TARGETS.mappingsNewMapping}
              startIcon={<AddRoundedIcon sx={{ fontSize: 18 }} />}
              onClick={() => setIsNewMappingOpen(true)}
              sx={{
                textTransform: "none",
                fontWeight: 700,
                fontSize: 14,
                borderRadius: "12px",
                px: 2.5,
                height: 40,
                flexShrink: 0,
              }}
            >
              New Mapping
            </AiaButton>
          </AiaBox>

          <AiaBox className="mt-4 flex flex-wrap items-center gap-2">
            <AiaBox
              className="flex flex-wrap items-center gap-2"
              data-tour={TOUR_TARGETS.mappingsStatusFilters}
            >
              {STATUS_FILTERS.map((filter) => (
                <AiaButton
                  key={filter.value}
                  onClick={() => handleStatusFilterChange(filter.value)}
                  sx={mappingsFilterButtonSx(statusFilter === filter.value)}
                >
                  {filter.label}
                </AiaButton>
              ))}
            </AiaBox>

            <AiaButton
              data-tour={TOUR_TARGETS.mappingsSort}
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
                    setPage(0);
                    setSortAnchor(null);
                  }}
                  sx={{ fontSize: MAPPINGS_FONT_SIZE }}
                >
                  {option.label}
                </AiaMenuItem>
              ))}
            </AiaMenu>

            <AiaButton
              data-tour={TOUR_TARGETS.mappingsProjectFilter}
              onClick={(event) => setProjectAnchor(event.currentTarget)}
              endIcon={<KeyboardArrowDownRoundedIcon sx={{ fontSize: 14 }} />}
              sx={{
                ...mappingsFilterButtonSx(projectFilter !== PROJECT_FILTER_ALL),
                minWidth: 170,
                justifyContent: "space-between",
              }}
            >
              {selectedProjectLabel}
            </AiaButton>

            <AiaMenu
              anchorEl={projectAnchor}
              open={Boolean(projectAnchor)}
              onClose={() => setProjectAnchor(null)}
              anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
              transformOrigin={{ vertical: "top", horizontal: "left" }}
            >
              {projectOptions.map((option) => (
                <AiaMenuItem
                  key={option.value}
                  selected={projectFilter === option.value}
                  onClick={() => handleProjectFilterChange(option.value)}
                  sx={{ fontSize: MAPPINGS_FONT_SIZE }}
                >
                  {option.label}
                </AiaMenuItem>
              ))}
            </AiaMenu>

            <AiaBox
              data-tour={TOUR_TARGETS.mappingsSearch}
              sx={{ width: { xs: "100%", sm: 220 } }}
            >
              <AiaSearchbox
                value={searchQuery}
                onChange={(value) => {
                  setSearchQuery(value);
                  setPage(0);
                }}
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
          </AiaBox>
        </AiaBox>

        <AiaBox className="min-w-0 px-5 pb-5">
          <AiaPaper
            elevation={0}
            data-tour={TOUR_TARGETS.mappingsTable}
            sx={{
              border: "1px solid #E5E7EB",
              borderRadius: MAPPINGS_BORDER_RADIUS,
              overflow: "hidden",
              backgroundColor: "#FFFFFF",
            }}
          >
            {mappings.failed && (
              <AiaBox
                role="alert"
                sx={{ display: "flex", alignItems: "center", gap: 1.5, px: 2, py: 1.25, borderBottom: "1px solid #FDE68A", bgcolor: "#FFFBEB" }}
              >
                <AiaText sx={{ fontSize: 13, color: "#92400E" }}>The mappings could not be loaded.</AiaText>
                <AiaButton size="small" variant="text" onClick={() => setReloadToken((value) => value + 1)}>
                  Retry
                </AiaButton>
              </AiaBox>
            )}
            <AllMappingsTable
              rows={mappings.rows}
              onOpen={handleOpenMapping}
              onUploadSql={(item) => setMappingUpload({ item, mode: "sql" })}
              onUploadExcel={(item) => setMappingUpload({ item, mode: "excel" })}
              isLoading={mappings.isLoading}
            />

            {!isLoadingMappings && <MappingsTableFooter
              total={filteredSummary.total}
              complete={filteredSummary.complete}
              partial={filteredSummary.partial}
              draft={filteredSummary.draft}
              page={page}
              rowsPerPage={rowsPerPage}
              filteredCount={mappings.total}
              onPageChange={setPage}
              onRowsPerPageChange={(value) => {
                setRowsPerPage(value);
                setPage(0);
              }}
            />}
          </AiaPaper>
        </AiaBox>
      </AiaBox>

      {isOpening && openSttmStatus !== "error" && (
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
              Loading mapping...
            </AiaText>
          </AiaPaper>
        </AiaBox>
      )}

      <NewMappingDialog
        open={isNewMappingOpen}
        onClose={() => setIsNewMappingOpen(false)}
        projectId={projectFilter !== PROJECT_FILTER_ALL ? projectFilter : undefined}
        projectOptions={projectOptions.filter((option) => option.value !== PROJECT_FILTER_ALL)}
        precedentMappings={precedentMappings}
      />
      {mappingUpload ? (
        <NewMappingDialog
          open
          onClose={() => setMappingUpload(null)}
          projectId={mappingUpload.item.projectId}
          projectOptions={[{
            value: mappingUpload.item.projectId,
            label: mappingUpload.item.projectName,
          }]}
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
