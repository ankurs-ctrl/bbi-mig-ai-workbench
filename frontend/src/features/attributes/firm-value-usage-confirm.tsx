"use client";

import CircularProgress from "@mui/material/CircularProgress";

import { AiaBox, AiaButton, useAiaAssistantDock, AiaPopupLayer, AIA_POPUP_Z_INDEX } from "@/components/ui";
import { AiaText } from "@/components/ui/aia-text";
import { WarningAmberRoundedIcon } from "@/utils/icons";

export type FirmValueUsageState =
  | { status: "loading" }
  | { status: "ready"; mappings: string[]; customRules: string[] }
  | { status: "error" };

type FirmValueUsageConfirmProps = {
  open: boolean;
  attributeName: string;
  projectName: string;
  usage: FirmValueUsageState;
  /** The mapping being edited, marked in the list. */
  currentMappingName?: string;
  onCancel: () => void;
  onConfirm: () => void;
};

const listSx = {
  m: 0,
  mt: 0.75,
  pl: 2.5,
  maxHeight: 180,
  overflowY: "auto",
  fontSize: 13,
  color: "#334155",
  lineHeight: 1.6,
} as const;

/**
 * Shown when a firm value is saved: it lists every mapping and custom rule in the
 * project that uses it, because the new value applies to all of them.
 * It closes only through its buttons, never by clicking the backdrop.
 */
export default function FirmValueUsageConfirm({
  open,
  attributeName,
  projectName,
  usage,
  currentMappingName,
  onCancel,
  onConfirm,
}: FirmValueUsageConfirmProps) {
  const { dockWidth: assistantDockWidth } = useAiaAssistantDock();
  if (!open) {
    return null;
  }

  const project = projectName.trim() || "this project";
  const mappings = usage.status === "ready" ? usage.mappings : [];
  const customRules = usage.status === "ready" ? usage.customRules : [];
  const otherMappings = mappings.filter((name) => name !== currentMappingName);

  return (
    <AiaPopupLayer
      role="dialog"
      aria-modal="true"
      aria-label="Update firm value everywhere?"
      sx={{
        position: "fixed",
        inset: 0,
        right: assistantDockWidth ? `${assistantDockWidth}px` : 0,
        zIndex: AIA_POPUP_Z_INDEX,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        p: 2,
      }}
    >
      {/* Backdrop: deliberately not clickable. */}
      <AiaBox sx={{ position: "absolute", inset: 0, bgcolor: "rgba(15, 23, 42, 0.45)" }} />

      <AiaBox
        sx={{
          position: "relative",
          width: "100%",
          maxWidth: 480,
          borderRadius: "16px",
          bgcolor: "#FFFFFF",
          border: "1px solid #E5E7EB",
          boxShadow: "0 24px 60px rgba(15, 23, 42, 0.18)",
          overflow: "hidden",
        }}
      >
        <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.25, px: 2.5, py: 2, borderBottom: "1px solid #F1F5F9" }}>
          <AiaBox
            sx={{
              width: 36,
              height: 36,
              borderRadius: "10px",
              bgcolor: "#FEF3C7",
              color: "#B45309",
              display: "inline-flex",
              alignItems: "center",
              justifyContent: "center",
              flexShrink: 0,
            }}
          >
            <WarningAmberRoundedIcon sx={{ fontSize: 20 }} />
          </AiaBox>
          <AiaText sx={{ fontSize: 16, fontWeight: 600, color: "var(--aia-text-color)" }}>
            Update firm value everywhere?
          </AiaText>
        </AiaBox>

        <AiaBox sx={{ px: 2.5, py: 2.25, fontSize: 14, color: "#475569", lineHeight: 1.5 }}>
          <AiaText sx={{ fontSize: 14, color: "#475569", lineHeight: 1.5 }}>
            <strong>{attributeName}</strong> is a firm value of {project}. Saving the new value updates it in every
            mapping and custom rule that uses it.
          </AiaText>

          {usage.status === "loading" ? (
            <AiaBox role="status" sx={{ display: "flex", alignItems: "center", gap: 1, mt: 2 }}>
              <CircularProgress size={16} />
              <AiaText sx={{ fontSize: 13, color: "#64748B" }}>Checking where it&apos;s used…</AiaText>
            </AiaBox>
          ) : usage.status === "error" ? (
            <AiaText sx={{ fontSize: 13, color: "#B45309", mt: 2 }}>
              Couldn&apos;t check where it&apos;s used. Saving still updates it everywhere it&apos;s used in {project}.
            </AiaText>
          ) : (
            <AiaBox sx={{ mt: 2 }} data-testid="firm-value-usages">
              {mappings.length ? (
                <>
                  <AiaText sx={{ fontSize: 13, fontWeight: 600, color: "#0f172a" }}>
                    Used in {mappings.length} mapping{mappings.length === 1 ? "" : "s"}
                    {otherMappings.length !== mappings.length && otherMappings.length
                      ? ` (${otherMappings.length} other)`
                      : ""}
                    :
                  </AiaText>
                  <AiaBox component="ul" sx={listSx}>
                    {mappings.map((name) => (
                      <li key={name}>
                        {name}
                        {name === currentMappingName ? (
                          <AiaText component="span" sx={{ fontSize: 12, color: "#64748B", ml: 0.5 }}>
                            (this mapping)
                          </AiaText>
                        ) : null}
                      </li>
                    ))}
                  </AiaBox>
                </>
              ) : (
                <AiaText sx={{ fontSize: 13, color: "#64748B" }}>Not used in any saved mapping yet.</AiaText>
              )}
              {customRules.length ? (
                <>
                  <AiaText sx={{ fontSize: 13, fontWeight: 600, color: "#0f172a", mt: 1.5 }}>
                    Used in {customRules.length} custom rule{customRules.length === 1 ? "" : "s"}:
                  </AiaText>
                  <AiaBox component="ul" sx={listSx}>
                    {customRules.map((name) => (
                      <li key={name}>{name}</li>
                    ))}
                  </AiaBox>
                </>
              ) : null}
            </AiaBox>
          )}
        </AiaBox>

        <AiaBox sx={{ display: "flex", justifyContent: "flex-end", gap: 1.25, px: 2.5, py: 2, borderTop: "1px solid #F1F5F9", bgcolor: "#FAFBFC" }}>
          <AiaButton variant="outlined" onClick={onCancel} sx={{ minWidth: 96, height: 38, borderRadius: "10px", textTransform: "none", fontWeight: 600 }}>
            Cancel
          </AiaButton>
          <AiaButton
            variant="contained"
            onClick={onConfirm}
            disabled={usage.status === "loading"}
            sx={{ minWidth: 96, height: 38, borderRadius: "10px", textTransform: "none", fontWeight: 600, boxShadow: "none" }}
          >
            Update everywhere
          </AiaButton>
        </AiaBox>
      </AiaBox>
    </AiaPopupLayer>
  );
}
