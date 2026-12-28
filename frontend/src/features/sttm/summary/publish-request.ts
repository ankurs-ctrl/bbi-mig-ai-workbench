import { AppError } from "@/api/errors/app-error";
import {
  getSttm,
  invalidateProjectSummaries,
  publishSttm,
  type STTMPublishPayload,
} from "@/services/projectService";

/**
 * How long the browser waits for the publish call. The server stops treating a
 * mapping as "publishing" after 15 minutes, so waiting longer would not help.
 */
export const PUBLISH_REQUEST_TIMEOUT_MS = 15 * 60 * 1000;
/**
 * After this long the user is told the publish is slow and may carry on with other work.
 * Many publishes finish at 35-40 s; at 30 s the notice was followed seconds later by
 * "Mapping published", which looked as if clicking "Wait here" had finished it.
 */
export const PUBLISH_SLOW_NOTICE_MS = 60 * 1000;
/** After choosing to wait, the user is offered the choice again this often. */
export const PUBLISH_SLOW_REMINDER_MS = 2 * 60 * 1000;
const STATUS_CHECK_INTERVAL_MS = 10 * 1000;

/** The server refused because this mapping is already being published. */
export function isPublishInProgressError(error: unknown): error is AppError {
  return (
    error instanceof AppError &&
    error.payload.statusCode === 409 &&
    /already being published/i.test(error.payload.message)
  );
}

/** The call ended without the server's answer, so the publish may still be running there. */
function endedWithoutAnswer(error: unknown): error is AppError {
  if (!(error instanceof AppError)) return false;
  const status = error.payload.statusCode;
  return status === undefined || status === 502 || status === 503 || status === 504;
}

const wait = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

/**
 * Publish a mapping and return the server's answer. If the call ends without an
 * answer (a time-out or a dropped connection), check the mapping until the server
 * says whether the publish finished, rather than reporting a failure that may
 * not be true.
 */
export async function publishMappingAndConfirm(
  sttmId: string,
  payload: STTMPublishPayload,
  previousVersion: number,
): Promise<Record<string, unknown>> {
  try {
    return await publishSttm(sttmId, payload, {
      timeout: PUBLISH_REQUEST_TIMEOUT_MS,
      // The caller shows the error (or a softer notice) itself.
      skipGlobalError: true,
    });
  } catch (error) {
    if (!endedWithoutAnswer(error)) throw error;
    return confirmPublishFinished(sttmId, previousVersion, error);
  }
}

async function confirmPublishFinished(
  sttmId: string,
  previousVersion: number,
  callError: AppError,
): Promise<Record<string, unknown>> {
  const deadline = Date.now() + PUBLISH_REQUEST_TIMEOUT_MS;
  while (Date.now() < deadline) {
    let record = null;
    try {
      record = (await getSttm(sttmId, { forceRefresh: true })).sttm;
    } catch {
      record = null; // A failed check is retried at the next interval.
    }
    if (record) {
      const newVersion = Number(record.current_version ?? 0) > previousVersion;
      if (newVersion && !record.publish_in_progress) {
        invalidateProjectSummaries();
        return {
          sttm_id: sttmId,
          snapshot_id: record.last_snapshot_id ?? null,
          version_number: record.current_version,
        };
      }
      // Only newer servers send the flag: false means nothing is running any more.
      if (record.publish_in_progress === false && !newVersion) {
        if (callError.payload.statusCode !== undefined) throw callError;
        throw new AppError({
          title: "Publish failed",
          message: "The publish did not finish, so the mapping was not changed. Please try publishing again.",
          icon: "error",
          source: "application",
        });
      }
    }
    await wait(STATUS_CHECK_INTERVAL_MS);
  }
  throw callError;
}
