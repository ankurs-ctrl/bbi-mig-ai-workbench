"use client";
import { useEffect, useMemo, useState } from "react";
import { getMappingsPage, type MappingsPage } from "@/services/projectService";
import { mappingItemFromSttm } from "./mapping-rows";
import type { AllMappingListItem, MappingSortOption, MappingStatusFilter } from "./all-mappings-data";

export const MAPPINGS_DEFAULT_ROWS_PER_PAGE = 50;
const SEARCH_DELAY_MS = 300;
const NO_TOTALS = { total: 0, complete: 0, partial: 0, draft: 0 };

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
  /** Change it to load the current page again (after a mapping changes elsewhere, or Retry). */
  reloadToken?: number;
  /** Project name to show when the server does not send one. */
  fallbackProjectName?: string;
  /**
   * The first page (no search, filter or sort), already loaded; it is shown without
   * asking the server until the list is reloaded.
   */
  preloaded?: MappingsPage;
};

/**
 * One page of mappings from the server: it searches, filters, sorts and pages them,
 * so only the rows on screen are sent. Typing in search waits briefly before asking.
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
  reloadToken = 0,
  fallbackProjectName = "",
  preloaded,
}: UseMappingsPageArgs) {
  const [debouncedSearch, setDebouncedSearch] = useState(search.trim());
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [search]);

  const requestKey = JSON.stringify({
    projectId,
    q: debouncedSearch,
    status,
    sort,
    offset: page * rowsPerPage,
    limit: rowsPerPage,
    project: projectFilter,
    reloadToken,
  });
  const preloadedKey = JSON.stringify({
    projectId,
    q: "",
    status: "all",
    sort: "latest-first",
    offset: 0,
    limit: MAPPINGS_DEFAULT_ROWS_PER_PAGE,
    project: "all",
    reloadToken: 0,
  });
  const usePreloaded = Boolean(preloaded) && requestKey === preloadedKey;
  const [result, setResult] = useState<{ key: string; data: MappingsPage } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);

  useEffect(() => {
    if (usePreloaded) return;
    const controller = new AbortController();
    // getMappingsPage reads only the query fields it knows.
    const request = JSON.parse(requestKey);
    getMappingsPage(request.projectId, request, controller.signal)
      .then((data) => setResult({ key: requestKey, data }))
      .catch(() => {
        if (!controller.signal.aborted) setFailedKey(requestKey);
      });
    return () => controller.abort();
  }, [requestKey, usePreloaded]);

  const failed = failedKey === requestKey;
  const current = result?.key === requestKey ? result.data : usePreloaded ? preloaded : undefined;
  const isFetching = !current && !failed;
  const data = failed ? null : current ?? result?.data ?? null;

  // A page past the end (rows were removed, or fewer matches): go to the last page.
  useEffect(() => {
    if (isFetching || !data || page === 0) return;
    if (data.items.length === 0 && data.total > 0) {
      setPage(Math.max(0, Math.ceil(data.total / rowsPerPage) - 1));
    }
  }, [data, isFetching, page, rowsPerPage, setPage]);

  const rows = useMemo<AllMappingListItem[]>(
    () =>
      (data?.items ?? []).map((item) =>
        mappingItemFromSttm(
          item,
          { project_id: item.project_id, project_name: item.project_name || fallbackProjectName },
          item.serial,
        ),
      ),
    [data, fallbackProjectName],
  );

  return {
    rows,
    total: data?.total ?? 0,
    totals: data?.totals ?? NO_TOTALS,
    projects: data?.projects ?? [],
    /** True while the page on screen is not yet the one asked for. */
    isLoading: isFetching,
    /** True until the first page has arrived. */
    isFirstLoad: !result && !failed && !usePreloaded,
    failed,
    /** The search text the shown rows were matched against. */
    appliedSearch: debouncedSearch,
  };
}
