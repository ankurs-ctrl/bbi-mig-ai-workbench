"use client";
import { useEffect, useMemo } from "react";
import { useWorkbenchSummary } from "@/services/workbench-data";
import type { STTMRecord } from "@/services/projectService";
import { useActivePublish } from "@/features/sttm/summary/publishing-tracker";
import { mappingItemFromSttm } from "./mapping-rows";
import {
  buildMappingStatusSummary,
  filterMappings,
  serialNumbersByCreation,
  sortMappings,
  type AllMappingListItem,
  type MappingSortOption,
  type MappingStatusFilter,
} from "./all-mappings-data";

export const MAPPINGS_DEFAULT_ROWS_PER_PAGE = 50;

type UseMappingsPageArgs = {
  /** A project id, or "all" for every project. */
  projectId: string;
  /** With projectId "all": only this project's mappings ("all" for every project). */
  projectFilter?: string;
  status: MappingStatusFilter;
  sort: MappingSortOption;
  search: string;
  page: number;
  rowsPerPage: number;
  setPage: (page: number) => void;
  /** Project name to show when the project is not in the loaded list. */
  fallbackProjectName?: string;
};

/**
 * One page of mappings from the workbench data loaded at sign-in. Searching,
 * filtering, sorting and paging happen here in the browser, with the same rules the
 * server used, so changing any of them asks the server nothing.
 */
export function useMappingsPage({
  projectId,
  projectFilter = "all",
  status,
  sort,
  search,
  page,
  rowsPerPage,
  setPage,
  fallbackProjectName = "",
}: UseMappingsPageArgs) {
  const { summary, isLoading, isReloading, failed, refreshFailed } = useWorkbenchSummary();
  // The mapping this browser is publishing shows "Publishing" even before the list reloads.
  const publishingSttmId = useActivePublish()?.sttmId ?? null;

  // Every mapping in scope with its mapping number. The server sends fixed numbers
  // (deleted and archived mappings keep their place, so others never shift); older
  // backends don't, so fall back to counting creation order within the scope.
  const all = useMemo(() => {
    if (!summary) return null;
    const names = new Map(summary.projects.map((project) => [String(project.project_id), project.project_name]));
    const records =
      projectId === "all"
        ? summary.sttms.filter((record) => names.has(String(record.project_id)))
        : summary.sttms.filter((record) => String(record.project_id) === String(projectId));
    const serverSerial = (record: STTMRecord) => (projectId === "all" ? record.serial : record.project_serial);
    const serials = records.every((record) => serverSerial(record))
      ? new Map(records.map((record) => [record.sttm_id, serverSerial(record) as number]))
      : serialNumbersByCreation(records);
    const items = records.map((record) =>
      mappingItemFromSttm(
        record.sttm_id === publishingSttmId ? { ...record, publish_in_progress: true } : record,
        {
          project_id: String(record.project_id),
          project_name: names.get(String(record.project_id)) ?? fallbackProjectName,
        },
        serials.get(record.sttm_id) ?? 0,
      ),
    );
    const projects = summary.projects
      .map((project) => ({ project_id: String(project.project_id), project_name: project.project_name }))
      .sort((a, b) => (a.project_name < b.project_name ? -1 : a.project_name > b.project_name ? 1 : 0));
    return { items, projects };
  }, [summary, projectId, fallbackProjectName, publishingSttmId]);

  const appliedSearch = search.trim();
  const matches = useMemo<AllMappingListItem[]>(
    () => (all ? sortMappings(filterMappings(all.items, status, appliedSearch, projectFilter), sort) : []),
    [all, status, appliedSearch, projectFilter, sort],
  );
  const totals = useMemo(() => buildMappingStatusSummary(matches), [matches]);
  const rows = useMemo(
    () => matches.slice(page * rowsPerPage, (page + 1) * rowsPerPage),
    [matches, page, rowsPerPage],
  );

  // A page past the end (rows were removed, or fewer matches): go to the last page.
  useEffect(() => {
    if (page > 0 && rows.length === 0 && matches.length > 0) {
      setPage(Math.max(0, Math.ceil(matches.length / rowsPerPage) - 1));
    }
  }, [matches.length, page, rows.length, rowsPerPage, setPage]);

  return {
    rows,
    total: matches.length,
    totals,
    projects: all?.projects ?? [],
    /** Every mapping in scope, before search, filters and paging. */
    allItems: all?.items ?? [],
    /** True while the mappings have not arrived yet, so the table shows "Loading", not "No saved mappings". */
    isLoading,
    /** True until the workbench data has loaded once. */
    isFirstLoad: isLoading,
    failed,
    /** The rows shown are being replaced by a fresh copy. */
    isRefreshing: Boolean(summary) && isReloading,
    /** The fresh copy could not be loaded; the rows shown are the earlier copy. */
    refreshFailed,
    /** The search text the shown rows were matched against. */
    appliedSearch,
  };
}
