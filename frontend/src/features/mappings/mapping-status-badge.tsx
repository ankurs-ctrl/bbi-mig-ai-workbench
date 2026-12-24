"use client";

import { AiaChip } from "@/components/ui/aia-chip";
import { AiaCircularProgress } from "@/components/ui";
import type { MappingListStatus } from "./all-mappings-data";

const STATUS_COLORS: Record<
  MappingListStatus,
  "default" | "success" | "warning" | "info"
> = {
  Complete: "success",
  Partial: "warning",
  Draft: "default",
  Publishing: "info",
};

type MappingStatusBadgeProps = {
  status: MappingListStatus;
};

export default function MappingStatusBadge({ status }: MappingStatusBadgeProps) {
  if (status === "Publishing") {
    return (
      <AiaChip
        label="Publishing…"
        color="info"
        size="small"
        icon={<AiaCircularProgress size={10} thickness={6} sx={{ color: "inherit" }} />}
      />
    );
  }
  return <AiaChip label={status} color={STATUS_COLORS[status]} size="small" />;
}
