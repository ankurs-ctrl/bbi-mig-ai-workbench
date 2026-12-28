"use client";
import CircularProgress from "@mui/material/CircularProgress";
import { AiaBox, AiaButton } from "@/components/ui";
import { AiaText } from "@/components/ui/aia-text";
import { reloadWorkbenchSummary } from "@/services/workbench-data";

type MappingsRefreshNoticeProps = {
  /** A fresh copy of the list is loading; the rows shown stay until it arrives. */
  refreshing: boolean;
  /** The fresh copy could not be loaded; the rows shown are the earlier copy. */
  failed: boolean;
};

/** A quiet line above the mappings table while it refreshes, or when a refresh failed. */
export default function MappingsRefreshNotice({ refreshing, failed }: MappingsRefreshNoticeProps) {
  if (refreshing) {
    return (
      <AiaBox
        role="status"
        data-testid="mappings-refreshing"
        sx={{ display: "flex", alignItems: "center", gap: 1, px: 2, py: 0.75, borderBottom: "1px solid #E5E7EB", bgcolor: "#F8FAFC" }}
      >
        <CircularProgress size={12} thickness={5} />
        <AiaText sx={{ fontSize: 12.5, color: "#475569" }}>Refreshing…</AiaText>
      </AiaBox>
    );
  }
  if (failed) {
    return (
      <AiaBox
        role="status"
        data-testid="mappings-refresh-failed"
        sx={{ display: "flex", alignItems: "center", gap: 1.5, px: 2, py: 0.75, borderBottom: "1px solid #FDE68A", bgcolor: "#FFFBEB" }}
      >
        <AiaText sx={{ fontSize: 12.5, color: "#92400E" }}>
          The list could not be refreshed just now. Showing the mappings from before.
        </AiaText>
        <AiaButton size="small" variant="text" onClick={() => void reloadWorkbenchSummary()}>
          Retry
        </AiaButton>
      </AiaBox>
    );
  }
  return null;
}
