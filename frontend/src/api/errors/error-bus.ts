import { AppError, parseAppError, type AppErrorIcon, type AppErrorParseOverrides, type AppErrorPayload } from './app-error';

type ErrorListener = (payload: AppErrorPayload | null) => void;

let activeListener: ErrorListener | null = null;
const errorQueue: AppErrorPayload[] = [];

function emitCurrentError() {
  activeListener?.(errorQueue[0] ?? null);
}

export function publishAppErrorPayload(payload: AppErrorPayload) {
  const isDuplicate = errorQueue.some(
    (queued) =>
      queued.title === payload.title &&
      queued.message === payload.message &&
      queued.code === payload.code &&
      queued.statusCode === payload.statusCode,
  );
  if (isDuplicate) return;
  errorQueue.push(payload);
  emitCurrentError();
}

export function registerGlobalErrorListener(listener: ErrorListener) {
  activeListener = listener;
  emitCurrentError();
  return () => {
    if (activeListener === listener) {
      activeListener = null;
    }
  };
}

export function dismissGlobalError() {
  errorQueue.shift();
  emitCurrentError();
}

export function showAppError(
  error: unknown,
  overrides: AppErrorParseOverrides = {},
): AppError {
  const appError = parseAppError(error, overrides);
  publishAppErrorPayload(appError.payload);
  return appError;
}

/** Report a non-API application error through the same global dialog. */
export function reportApplicationError(
  payload: AppErrorParseOverrides & Pick<AppErrorPayload, 'message'>,
): AppError {
  return showAppError(null, {
    source: 'application',
    title: payload.title ?? 'Application error',
    icon: payload.icon ?? 'error',
    ...payload,
  });
}

/**
 * Show a failure in the app's own message pop-up (never the browser's alert).
 * An API error the request already showed is not shown twice.
 */
export function showErrorMessage(
  error: unknown,
  options: { title: string; fallbackMessage: string; icon?: AppErrorIcon },
): AppError {
  if (error instanceof AppError) return showAppError(error);
  const message = error instanceof Error && error.message ? error.message : options.fallbackMessage;
  return reportApplicationError({ title: options.title, message, icon: options.icon ?? 'error' });
}

export function handleApiClientError(
  error: unknown,
  overrides: AppErrorParseOverrides = {},
  options: { silent?: boolean } = {},
): AppError {
  const appError = parseAppError(error, overrides);
  if (!options.silent) {
    publishAppErrorPayload(appError.payload);
  }
  return appError;
}
