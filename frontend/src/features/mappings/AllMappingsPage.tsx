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
  getAllProjectsSummary,
  getCachedProjectsSummary,
  subscribeProjectMetadata,
  type ProjectRecord,
  type STTMRecord,
  type ProjectsSummary,
} from "@/services/projectService";
import {
  clearOpenSttmNavigation,
} from "@/features/sttm/store/sttm-builder-slice";
import AllMappingsTable from "./all-mappings-table";
import {
  SORT_OPTIONS,
  STATUS_FILTERS,
  buildMappingStatusSummary,
  filterMappings,
  resolveStatusFilterFromParam,
  sortMappings,
  type AllMappingListItem,
  type MappingSortOption,
  type MappingStatusFilter,
} from "./all-mappings-data";
import { openMappingInBuilder } from "./load-mapping-workspace";
import MappingsTableFooter from "./mappings-table-footer";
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

const DEFAULT_ROWS_PER_PAGE = 5;
const DEFAULT_PROJECT_FILTER_OPTIONS: ProjectFilterOption[] = [
  { value: PROJECT_FILTER_ALL, label: "All Projects" },
];

function initialsFor(name?: string | null) {
  const value = (name || "AI Workbench").trim();
  const parts = value.split(/\s+/).filter(Boolean);
  return (parts.length > 1 ? `${parts[0][0]}${parts[1][0]}` : value.slice(0, 2)).toUpperCase();
}

function formatCreatedAt(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return `${date.toLocaleDateString("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  })} · ${date.toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  })}`;
}

function relativeTime(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  const deltaMs = Date.now() - date.getTime();
  if (Number.isNaN(deltaMs)) return "—";
  const minutes = Math.max(0, Math.floor(deltaMs / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function statusForSttm(record: STTMRecord) {
  const normalized = record.status?.toUpperCase();
  if (normalized === "COMPLETE" || normalized === "COMPLETED" || normalized === "PUBLISHED") {
    return "Complete" as const;
  }
  if (normalized === "DRAFT" && !record.mapped_count) {
    return "Draft" as const;
  }
  return "Partial" as const;
}

function mappingItemFromSttm(
  record: STTMRecord,
  project: ProjectRecord,
  index: number,
): AllMappingListItem {
  const metadata = record.metadata ?? {};
  const sourceSummary =
    typeof metadata.source_summary === "string" ? metadata.source_summary : null;
  const description =
    typeof record.description === "string" && record.description.trim()
      ? record.description
      : null;
  const createdByName =
    metadata.bootstrap_origin === "project_template" && typeof metadata.created_by_name === "string" && metadata.created_by_name.trim()
      ? metadata.created_by_name.trim()
      : typeof metadata.actor_user_id === "string" && metadata.actor_user_id.trim()
      ? metadata.actor_user_id
      : typeof metadata.created_by === "string" && metadata.created_by.trim()
        ? metadata.created_by
        : null;
  const target = record.target_table || "Target not selected";
  const mapped = `${record.mapped_count ?? 0}/${record.mapping_count ?? 0}`;

  return {
    id: record.sttm_id,
    index,
    name: record.sttm_name || target,
    qualifiedName: target,
    status: statusForSttm(record),
    projectId: project.project_id,
    projectName: project.project_name,
    aiSummary:
      sourceSummary ||
      description ||
      `STTM draft for ${target}. ${mapped} mapped row${record.mapping_count === 1 ? "" : "s"}; latest semantic bundle ${
        record.semantic_bundle_id ? "is linked" : "has not been linked yet"
      }.`,
    createdBy: {
      initials: initialsFor(createdByName),
      name: createdByName || "AI Workbench",
    },
    createdAt: formatCreatedAt(record.updated_at ?? record.created_at),
    relativeTime: relativeTime(record.updated_at ?? record.created_at),
    logicalTargetKey: typeof metadata.logical_target_table_key === "string" ? metadata.logical_target_table_key : undefined,
    sourceSystemKey: typeof metadata.source_system_key === "string" ? metadata.source_system_key : undefined,
  };
}

function summaryMappingRows({projects,sttms}: ProjectsSummary): AllMappingListItem[] {
  const projectById=new Map(projects.map(project=>[project.project_id,project]));
  return sttms.map(record=>({record,project:projectById.get(record.project_id)}))
    .filter((item): item is {record:STTMRecord;project:ProjectRecord}=>Boolean(item.project))
    .sort((a,b)=>new Date(b.record.updated_at ?? b.record.created_at ?? 0).getTime()
      -new Date(a.record.updated_at ?? a.record.created_at ?? 0).getTime())
    .map(({record,project},index)=>mappingItemFromSttm(record,project,index+1));
}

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
  const [rowsPerPage, setRowsPerPage] = useState(DEFAULT_ROWS_PER_PAGE);
  const [initialSummary] = useState(() => getCachedProjectsSummary());
  const [mappingRows, setMappingRows] = useState<AllMappingListItem[]>(() =>
    initialSummary ? summaryMappingRows(initialSummary) : []);
  const [isLoadingMappings, setIsLoadingMappings] = useState(!initialSummary);
  const [projectOptions, setProjectOptions] =
    useState<ProjectFilterOption[]>(() => initialSummary ? [
      {value:PROJECT_FILTER_ALL,label:"All Projects"},
      ...initialSummary.projects.map(project=>({value:project.project_id,label:project.project_name})),
    ] : DEFAULT_PROJECT_FILTER_OPTIONS);

  useEffect(() => {
    dispatch(clearOpenSttmNavigation());
  }, [dispatch]);

  useEffect(() => {
    let cancelled = false;

    async function loadMappingsFromBackend() {
      const { projects, sttms } = await getAllProjectsSummary();
      if (cancelled) return;

      setProjectOptions([
        { value: PROJECT_FILTER_ALL, label: "All Projects" },
        ...projects.map((project) => ({
          value: project.project_id,
          label: project.project_name,
        })),
      ]);

      setMappingRows(summaryMappingRows({projects,sttms}));
      setIsLoadingMappings(false);
    }

    const unsubscribe = subscribeProjectMetadata(() => { void loadMappingsFromBackend().catch(() => {}); });
    loadMappingsFromBackend().catch((error) => {
      if (process.env.NODE_ENV === "development") {
        console.warn("Project/STTM metadata is unavailable; showing no saved mappings.", error);
      }
      if (!cancelled) {
        setMappingRows([]);
        setProjectOptions(DEFAULT_PROJECT_FILTER_OPTIONS);
        setIsLoadingMappings(false);
      }
    });

    return () => {
      cancelled = true; unsubscribe();
    };
  }, []);

  const filteredRows = useMemo(() => {
    const filtered = filterMappings(
      mappingRows,
      statusFilter,
      searchQuery,
      projectFilter,
    );
    return sortMappings(filtered, sortBy);
  }, [mappingRows, projectFilter, searchQuery, sortBy, statusFilter]);

  const filteredSummary = useMemo(
    () => buildMappingStatusSummary(filteredRows),
    [filteredRows],
  );

  const maxPage = Math.max(0, Math.ceil(filteredRows.length / rowsPerPage) - 1);
  const visiblePage = Math.min(page, maxPage);

  const paginatedRows = useMemo(() => {
    const start = visiblePage * rowsPerPage;
    return filteredRows.slice(start, start + rowsPerPage);
  }, [filteredRows, rowsPerPage, visiblePage]);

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
                placeholder="Search mappings..."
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
            <AllMappingsTable
              rows={paginatedRows}
              onOpen={handleOpenMapping}
              onUploadSql={(item) => setMappingUpload({ item, mode: "sql" })}
              onUploadExcel={(item) => setMappingUpload({ item, mode: "excel" })}
              isLoading={isLoadingMappings}
            />

            {!isLoadingMappings && <MappingsTableFooter
              total={filteredSummary.total}
              complete={filteredSummary.complete}
              partial={filteredSummary.partial}
              draft={filteredSummary.draft}
              page={visiblePage}
              rowsPerPage={rowsPerPage}
              filteredCount={filteredRows.length}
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
        precedentMappings={mappingRows
          .filter((mapping) => mapping.status === "Complete")
          .map((mapping) => ({
            id: mapping.id,
            name: mapping.name,
            projectName: mapping.projectName,
          }))}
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
