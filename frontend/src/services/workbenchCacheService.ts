import { invalidateRecommendationCache } from "@/services/recommendationService";
import { invalidateDatabaseMetadataCache } from "@/services/dbService";
import {
  getCachedProjectsSummary,
  invalidateProjectMetadataCache,
  keepProjectsSummaryWhileRefreshing,
} from "@/services/projectService";

/**
 * Clear user-visible read caches. Durable drafts and authenticated session state remain intact.
 * The projects and mappings lists on screen are kept (marked out of date) and shown until
 * the fresh copy arrives, so Refresh never blanks them while the server is busy.
 */
export function refreshAllWorkbenchData() {
  const shown = getCachedProjectsSummary();
  invalidateProjectMetadataCache();
  if (shown) keepProjectsSummaryWhileRefreshing(shown);
  invalidateDatabaseMetadataCache();
  invalidateRecommendationCache();
}
