"use client";

import { useEffect, useState } from "react";
import { AppError } from "@/api/errors/app-error";
import { authService } from "@/services/authService";
import { onSessionFailure } from "@/services/session-cache-scope";

/**
 * Whether the app has confirmed the user's session.
 * - "checking": the session call has not answered yet.
 * - "signed-in": the server accepted the session.
 * - "no-access": signed in, but the account has no permission here (403).
 * - "signed-out": no valid session (401), or the check could not be done.
 * Later session failures (e.g. an expired cookie) update it too.
 */
export type SignedInStatus = "checking" | "signed-in" | "no-access" | "signed-out";

function statusFromError(error: unknown): SignedInStatus {
  return error instanceof AppError && error.payload.statusCode === 403 ? "no-access" : "signed-out";
}

export function useSignedInStatus(): SignedInStatus {
  const [status, setStatus] = useState<SignedInStatus>("checking");

  useEffect(() => {
    let cancelled = false;
    const unsubscribe = onSessionFailure((error) => {
      if (!cancelled) setStatus(statusFromError(error));
    });
    authService
      .getSession()
      .then(() => {
        if (!cancelled) setStatus("signed-in");
      })
      .catch((error: unknown) => {
        if (!cancelled) setStatus(statusFromError(error));
      });
    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, []);

  return status;
}
