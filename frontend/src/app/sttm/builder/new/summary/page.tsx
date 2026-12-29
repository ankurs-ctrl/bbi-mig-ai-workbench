"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useSttmBuilderContext } from "@/features/sttm/context/sttm-builder-context";
import { SummaryWorkspace } from "@/features/sttm/summary/summary-workspace";
import { AiaLoadingOverlay } from "@/components/ui";
import { MODAL_ABOVE_AI_CHAT_Z_INDEX } from "@/features/ai-agent/ai-chat-layout-constants";
import { useScreenLoader } from "@/features/layout/screen-loading";

export default function SummaryPage() {
  const router = useRouter();
  const { sources, targets, derivedSources, mappings, loadState, targetAttributeGroup, activeSttmId, sessionHydrated, openSttmStatus } =
    useSttmBuilderContext();
  const routeBase =
    process.env.NEXT_PUBLIC_DURABLE_STTM_ROUTE_V1 !== "false" && activeSttmId
      ? `/sttm/builder/${encodeURIComponent(activeSttmId)}`
      : "/sttm/builder/new";

  const hasSelectedInputs =
    sources.some((table) => table.isSelected) || derivedSources.some((source) => source.isSelected);
  const hasSelectedTarget = targets.some((table) => table.isSelected);
  const hasTargetColumns = (targetAttributeGroup?.columns?.filter((col) => col.name).length ?? 0) > 0;
  const hasSavedMappingRows = Boolean(activeSttmId && mappings.length);
  const hasReadyInputs = hasSelectedInputs || hasSavedMappingRows;
  const hasReadyTarget = hasSelectedTarget || hasSavedMappingRows;
  const savedWorkspaceHydrating = !sessionHydrated || openSttmStatus === "loading";

  useEffect(() => {
    if (savedWorkspaceHydrating) return;
    if (!hasReadyInputs || !hasReadyTarget) {
      router.replace(routeBase);
      return;
    }

    if (loadState.attributes === "loading" || loadState.attributes === "idle") {
      return;
    }

    if (mappings.length === 0 || (!activeSttmId && !hasTargetColumns)) {
      router.replace(`${routeBase}/mapping`);
    }
  }, [
    hasReadyInputs,
    hasReadyTarget,
    hasTargetColumns,
    loadState.attributes,
    mappings.length,
    activeSttmId,
    router,
    routeBase,
    savedWorkspaceHydrating,
  ]);

  // Mirrors the effect above: whenever it declines to settle on a destination,
  // show a loader instead of mounting a half-built workspace the user may be
  // redirected away from a moment later.
  const isResolvingAttributes = savedWorkspaceHydrating || (!activeSttmId && (loadState.attributes === "loading" || loadState.attributes === "idle"));
  const willRedirect =
    !hasReadyInputs ||
    !hasReadyTarget ||
    (!isResolvingAttributes && (mappings.length === 0 || (!activeSttmId && !hasTargetColumns)));

  // Hide the mapping step bar while "Preparing final mapping & summary…" shows.
  useScreenLoader(isResolvingAttributes || willRedirect);

  if (isResolvingAttributes || willRedirect) {
    // Blocks the header and sidebar too, like the other page loaders.
    return (
      <div className="flex h-full min-h-0 w-full min-w-0 flex-1 bg-white">
        <AiaLoadingOverlay
          blocking
          zIndex={MODAL_ABOVE_AI_CHAT_Z_INDEX}
          open
          label="Preparing final mapping & summary…"
        />
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 w-full min-w-0 flex-1 flex-col overflow-hidden bg-white">
      <SummaryWorkspace />
    </div>
  );
}
