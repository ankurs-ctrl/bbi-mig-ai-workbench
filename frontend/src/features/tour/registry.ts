import type { TourDefinition, TourId, TourStep } from "./types/tour.types";
import { landingTour } from "./content/landing.tour";
import { dashboardTour } from "./content/dashboard.tour";
import { projectsTour } from "./content/projects.tour";
import { mappingsTour } from "./content/mappings.tour";
import { administrationUserManagementTour } from "./content/administration-user-management.tour";
import {
  newMappingExcelPickerTour,
  newMappingSqlEditTour,
  newMappingSqlPickerTour,
  newMappingTour,
  newMappingUploadReviewTour,
} from "./content/new-mapping.tour";
import { newProjectTour } from "./content/new-project.tour";
import { sttmTableSelectionTour } from "./content/sttm-table-selection.tour";
import { sttmTablesSelectedTour } from "./content/sttm-tables-selected.tour";
import { sttmDerivedTableTour } from "./content/sttm-derived-table.tour";
import { sttmJoinDefinitionsTour } from "./content/sttm-join-definitions.tour";
import { sttmMappingTour } from "./content/sttm-mapping.tour";
import { sttmMappingAutomapTour } from "./content/sttm-mapping-automap.tour";
import { sttmDataPreviewTour } from "./content/sttm-data-preview.tour";
import { sttmDataLineageTour } from "./content/sttm-data-lineage.tour";
import { sttmPreprocessTour } from "./content/sttm-preprocess.tour";
import { sttmPublishTour } from "./content/sttm-publish.tour";
import { sttmSqlPreviewTour } from "./content/sttm-sql-preview.tour";
import { sttmSummaryTour } from "./content/sttm-summary.tour";
import { sttmDbtConversionTour } from "./content/sttm-dbt-conversion.tour";
import { sttmTestCasesTour } from "./content/sttm-test-cases.tour";
import { sttmSelectTablesSqlTour } from "./content/sttm-select-tables-sql.tour";
import { sttmSelectTablesDataPreviewTour } from "./content/sttm-select-tables-data-preview.tour";
import { sttmTableRelationshipsTour } from "./content/sttm-table-relationships.tour";

/** All tour definitions keyed by id. */
export const TOUR_REGISTRY: Record<TourId, TourDefinition> = {
  landing: landingTour,
  dashboard: dashboardTour,
  projects: projectsTour,
  mappings: mappingsTour,
  "administration-user-management": administrationUserManagementTour,
  "new-mapping": newMappingTour,
  "new-mapping-sql-picker": newMappingSqlPickerTour,
  "new-mapping-excel-picker": newMappingExcelPickerTour,
  "new-mapping-upload-review": newMappingUploadReviewTour,
  "new-mapping-sql-edit": newMappingSqlEditTour,
  "new-project": newProjectTour,
  "sttm-table-selection": sttmTableSelectionTour,
  "sttm-tables-selected": sttmTablesSelectedTour,
  "sttm-derived-table": sttmDerivedTableTour,
  "sttm-join-definitions": sttmJoinDefinitionsTour,
  "sttm-mapping": sttmMappingTour,
  "sttm-mapping-automap": sttmMappingAutomapTour,
  "sttm-data-preview": sttmDataPreviewTour,
  "sttm-data-lineage": sttmDataLineageTour,
  "sttm-preprocess": sttmPreprocessTour,
  "sttm-publish": sttmPublishTour,
  "sttm-sql-preview": sttmSqlPreviewTour,
  "sttm-summary": sttmSummaryTour,
  "sttm-dbt-conversion": sttmDbtConversionTour,
  "sttm-test-cases": sttmTestCasesTour,
  "sttm-select-tables-sql": sttmSelectTablesSqlTour,
  "sttm-select-tables-data-preview": sttmSelectTablesDataPreviewTour,
  "sttm-table-relationships": sttmTableRelationshipsTour,
};

/** Ordered segments for the full STTM Builder end-to-end tour. */
export const STTM_FULL_TOUR_SEQUENCE: TourId[] = [
  "sttm-table-selection",
  "sttm-tables-selected",
  "sttm-derived-table",
  "sttm-mapping",
  "sttm-mapping-automap",
  "sttm-preprocess",
  "sttm-publish",
  "sttm-sql-preview",
];

/** App onboarding flow from landing through dashboard. */
export const APP_ONBOARDING_SEQUENCE: TourId[] = [
  "landing",
  "dashboard",
  "new-mapping",
];

export function getTourById(id: TourId): TourDefinition {
  return TOUR_REGISTRY[id];
}

export function getAllTours(): TourDefinition[] {
  return Object.values(TOUR_REGISTRY);
}

/**
 * Tab, modal, and state-specific tours share routes with page tours.
 * Exclude them from path-based defaults so STTM Sheet resolves to sttm-summary,
 * not sttm-data-lineage / sttm-sql-preview, etc.
 */
export const CONTEXTUAL_TOUR_IDS = new Set<TourId>([
  "new-mapping",
  "new-mapping-sql-picker",
  "new-mapping-excel-picker",
  "new-mapping-upload-review",
  "new-mapping-sql-edit",
  "new-project",
  "sttm-tables-selected",
  "sttm-derived-table",
  "sttm-join-definitions",
  "sttm-mapping-automap",
  "sttm-data-preview",
  "sttm-data-lineage",
  "sttm-sql-preview",
  "sttm-dbt-conversion",
  "sttm-test-cases",
  "sttm-preprocess",
  "sttm-publish",
  "sttm-select-tables-sql",
  "sttm-select-tables-data-preview",
  "sttm-table-relationships",
]);

const SAVED_STTM_PATH = /^\/sttm\/builder\/(?!new(?:\/|$))([^/]+)(\/.*)?$/;

/**
 * Saved mappings render the same builder screens at `/sttm/builder/<id>/...`,
 * but tours are defined against `/sttm/builder/new/...`. Map one onto the other.
 */
export function normalizeTourPath(pathname: string): string {
  const trimmed = pathname.replace(/\/$/, "") || "/";
  const match = trimmed.match(SAVED_STTM_PATH);
  if (!match) return trimmed;
  return `/sttm/builder/new${match[2] ?? ""}`;
}

/**
 * Rewrite a tour step's `/sttm/builder/new/...` route to the saved mapping the
 * user is on, so stepping through the tour doesn't navigate away from it.
 */
export function localizeTourRoute(route: string, pathname: string): string {
  const match = pathname.replace(/\/$/, "").match(SAVED_STTM_PATH);
  if (!match || !route.startsWith("/sttm/builder/new")) return route;
  return `/sttm/builder/${match[1]}${route.slice("/sttm/builder/new".length)}`;
}

/** Resolve the primary tour for a given pathname (prefers the most specific route). */
export function resolveTourForPath(pathname: string): TourDefinition | undefined {
  const normalized = normalizeTourPath(pathname);

  let bestMatch: { tour: TourDefinition; routeLength: number } | undefined;

  for (const tour of getAllTours()) {
    if (CONTEXTUAL_TOUR_IDS.has(tour.id)) continue;

    for (const route of tour.routes) {
      const normalizedRoute = route.replace(/\/$/, "") || "/";
      const isMatch =
        normalized === normalizedRoute ||
        normalized.startsWith(`${normalizedRoute}/`);

      if (!isMatch) continue;

      if (!bestMatch || normalizedRoute.length > bestMatch.routeLength) {
        bestMatch = { tour, routeLength: normalizedRoute.length };
      }
    }
  }

  return bestMatch?.tour;
}

/** Flatten multiple tour segments into one continuous step list (for full-flow tours). */
export function buildCombinedTourSteps(tourIds: TourId[]): TourStep[] {
  return tourIds.flatMap((id) => TOUR_REGISTRY[id].steps);
}

/** Total step count for a tour or combined sequence. */
export function getTourStepCount(tourIds: TourId | TourId[]): number {
  const ids = Array.isArray(tourIds) ? tourIds : [tourIds];
  return buildCombinedTourSteps(ids).length;
}
