"use client";

import { AiaBox, AiaCircularProgress } from "@/components/ui";
import { AiaText } from "@/components/ui/aia-text";

/**
 * A spinner over the chat panel only (never the whole app) while a chat from the
 * history opens or a history menu action (pin, rename, archive, delete) runs.
 * The parent must be ``position: relative``.
 */
export function AiChatBusyOverlay({ label }: { label: string | null }) {
  if (!label) return null;
  return (
    <AiaBox
      role="status"
      aria-live="polite"
      aria-busy="true"
      data-testid="chat-panel-busy"
      sx={{
        position: "absolute",
        inset: 0,
        zIndex: 5,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: 1.25,
        backgroundColor: "rgba(255, 255, 255, 0.9)",
        color: "#64748b",
      }}
    >
      <AiaCircularProgress size={28} sx={{ color: "var(--aia-button-color)" }} />
      <AiaText sx={{ fontSize: 13 }}>{label}</AiaText>
    </AiaBox>
  );
}
