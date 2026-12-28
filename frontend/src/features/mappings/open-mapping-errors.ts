import { AppError } from "@/api/errors/app-error";
import { reportApplicationError, showAppError } from "@/api/errors/error-bus";
import { getCachedProjectsSummary, removeResourceFromListings } from "@/services/projectService";

/**
 * Opening a mapping from a list failed (its details were loaded quietly).
 *
 * The mapping no longer exists (someone deleted or archived it after the list was
 * loaded): say so in plain words with its name, and take it off the lists at once.
 * Any other server error shows the usual error pop-up, as before.
 */
export function reportMappingOpenFailure(sttmId: string, error: unknown) {
  if (!(error instanceof AppError)) return; // Not a server answer: nothing was shown before either.
  const status = error.payload.statusCode;
  if (status === 404 || status === 410) {
    const name = getCachedProjectsSummary()?.sttms.find((row) => String(row.sttm_id) === String(sttmId))?.sttm_name;
    removeResourceFromListings("mapping", String(sttmId));
    reportApplicationError({
      title: "Mapping no longer available",
      message: `${name ? `“${name}”` : "This mapping"} no longer exists. Someone may have deleted or archived it, so it has been removed from the list.`,
      icon: "warning",
    });
    return;
  }
  showAppError(error);
}
