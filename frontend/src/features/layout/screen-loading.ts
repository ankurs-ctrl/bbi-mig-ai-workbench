"use client";

import { useEffect, useSyncExternalStore } from "react";

/**
 * Tracks whether a full-screen page loader is showing (session check or no-access
 * message, saved mapping, final summary). While one is, the mapping step bar and the
 * mapping name strip stay hidden,
 * so the screen shows only the loader and everything else appears together after.
 */
let openLoaders = 0;
const listeners = new Set<() => void>();

function notify() {
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Call in a page loader: counts it as open while `active` is true. */
export function useScreenLoader(active: boolean) {
  useEffect(() => {
    if (!active) return;
    openLoaders += 1;
    notify();
    return () => {
      openLoaders -= 1;
      notify();
    };
  }, [active]);
}

/** True while any page loader is open. */
export function useIsScreenLoading(): boolean {
  return useSyncExternalStore(subscribe, () => openLoaders > 0, () => false);
}
