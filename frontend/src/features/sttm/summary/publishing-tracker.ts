"use client";

import { useSyncExternalStore } from "react";

/**
 * The publish this browser is running right now, if any. It lives outside
 * React so it outlasts page changes: the user may leave the summary page and
 * keep working while a slow publish finishes in the background.
 */
export type ActivePublish = {
  mappingName: string;
  /** The mapping's id; null until a new mapping has been created for the publish. */
  sttmId: string | null;
};

let active: ActivePublish | null = null;
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getActivePublish(): ActivePublish | null {
  return active;
}

export function startPublishTracking(mappingName: string) {
  active = { mappingName, sttmId: null };
  emit();
}

export function setPublishTrackingMapping(sttmId: string) {
  if (!active || active.sttmId === sttmId) return;
  active = { ...active, sttmId };
  emit();
}

export function stopPublishTracking() {
  if (!active) return;
  active = null;
  emit();
}

/** The publish running in this browser, kept up to date. */
export function useActivePublish(): ActivePublish | null {
  return useSyncExternalStore(subscribe, getActivePublish, () => null);
}
