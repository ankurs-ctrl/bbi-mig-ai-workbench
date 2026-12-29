"use client";
import { AiaBox, AiaIconButton, AiaTooltip } from '@/components/ui';

import { AiaButton } from "@/components/ui/aia-button";
import { CLIENT_CONFIG as config } from "@/config/client.config";
import { EastRoundedIcon, PublishRoundedIcon } from '@/utils/icons';
import { BuilderHeaderStatsPill } from "./builder-header-stats-pill";
import { BuilderStepNav, type BuilderStepId } from "./builder-step-nav";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";

type BuilderContentHeaderProps = {
  currentStep: BuilderStepId;
  sourceTableCount?: number;
  joinCount?: number;
  tableCount?: number;
  mappingCount?: number;
  onNext?: () => void;
  onPublish?: () => void;
  onStepChange?: (step: BuilderStepId) => void;
  embedded?: boolean;
  nextDisabled?: boolean;
  publishDisabled?: boolean;
  /** "light": a light step bar with dark text (beside the sidebar); "dark": inside the dark header. */
  tone?: "dark" | "light";
  /** Shown as a back arrow at the left of the light step bar (e.g. back to the project). */
  onBack?: () => void;
  backLabel?: string;
};

const headerActionStrokeColor = config.branding.colors.button.secondary;

export const builderHeaderActionStrokeColor = headerActionStrokeColor;

export const builderHeaderActionButtonSx = {
  minWidth: 0,
  gap: 0.5,
  flexShrink: 0,
  transition: "transform 0.15s ease",
  "&:hover:not(.Mui-disabled)": {
    transform: "scale(0.96)",
  },
} as const;

const nextButtonSx = builderHeaderActionButtonSx;

export default function BuilderContentHeader({
  currentStep,
  sourceTableCount = 0,
  joinCount = 0,
  tableCount = 0,
  mappingCount = 0,
  onNext,
  onPublish,
  onStepChange,
  embedded = false,
  nextDisabled = false,
  publishDisabled = false,
  tone = "dark",
  onBack,
  backLabel = "Back",
}: BuilderContentHeaderProps) {
  const light = tone === "light";
  // On the light step bar: the brand's dark colour as outline and text, transparent
  // background (the light-blue outline used on the dark header would be too faint here).
  const actionStrokeColor = light ? config.branding.colors.primary : headerActionStrokeColor;
  // The light step bar is shorter than the old header, so its buttons are smaller.
  const actionSize = light ? "medium" : "large";
  const statsPill =
    currentStep === 1 ? (
      <BuilderHeaderStatsPill
        items={[
          { value: sourceTableCount, label: "tables" },
          { value: joinCount, label: "joins" },
        ]}
      />
    ) : (
      <BuilderHeaderStatsPill
        items={[
          { value: tableCount, label: "tables" },
          { value: mappingCount, label: "mappings" },
        ]}
      />
    );

  return (
    <AiaBox
      sx={{
        width: "100%",
        minHeight: light ? 0 : embedded ? 44 : 54,
        // Light bar: back arrow | steps in the centre | counts and action button. The
        // two side columns share the leftover space equally, so the steps stay centred.
        ...(light
          ? {
              display: "grid",
              gridTemplateColumns: "minmax(max-content, 1fr) minmax(0, auto) minmax(max-content, 1fr)",
              alignItems: "center",
              columnGap: 2,
            }
          : { display: "flex", alignItems: "center", justifyContent: "space-between", gap: 2 }),
        px: embedded ? 0 : 2,
        borderBottom: embedded ? "none" : "1px solid var(--color-soft-border)",
        backgroundColor: embedded ? "transparent" : "var(--color-surface)",
      }}
    >
      {light ? (
        <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.25 }}>
          {onBack ? (
            <AiaTooltip title={backLabel}>
              <AiaIconButton
                size="small"
                aria-label={backLabel}
                onClick={onBack}
                sx={{ color: config.branding.colors.primary, "&:hover": { bgcolor: "rgba(15,23,42,0.06)" } }}
              >
                {/* The "East" arrow, turned to point left, has a longer line than the usual back arrow. */}
                <EastRoundedIcon sx={{ fontSize: 24, transform: "rotate(180deg)" }} />
              </AiaIconButton>
            </AiaTooltip>
          ) : null}
        </AiaBox>
      ) : null}
      <BuilderStepNav
        centered={light}
        currentStep={currentStep}
        onStepChange={onStepChange}
        tone={embedded && tone === "dark" ? "header" : "default"}
      />

      <AiaBox
        sx={{
          display: "flex",
          alignItems: "center",
          justifyContent: "flex-end",
          gap: 1.25,
          flexShrink: 0,
          ml: light ? 0 : 2,
        }}
      >
        {statsPill}
        {currentStep === 1 ? (
          <AiaButton
            data-tour={TOUR_TARGETS.sttmNextButton}
            variant="outlined"
            rounded="sm"
            size={actionSize}
            customColor={actionStrokeColor}
            endIcon={<EastRoundedIcon sx={{ fontSize: 14 }} />}
            onClick={onNext}
            disabled={nextDisabled}
            sx={nextButtonSx}
          >
            Next
          </AiaButton>
        ) : currentStep === 2 ? (
          <AiaButton
            data-tour={TOUR_TARGETS.sttmNextButton}
            variant="outlined"
            rounded="sm"
            size={actionSize}
            customColor={actionStrokeColor}
            endIcon={<EastRoundedIcon sx={{ fontSize: 14 }} />}
            onClick={onNext}
            sx={nextButtonSx}
          >
            Next
          </AiaButton>
        ) : (
          <AiaButton
            data-tour={TOUR_TARGETS.sttmSummaryPublishMapping}
            variant="outlined"
            rounded="sm"
            size={actionSize}
            customColor={actionStrokeColor}
            endIcon={<PublishRoundedIcon sx={{ fontSize: 14 }} />}
            disabled={publishDisabled}
            onClick={onPublish}
            sx={nextButtonSx}
          >
            Publish Mapping
          </AiaButton>
        )}
      </AiaBox>
    </AiaBox>
  );
}

export type { BuilderStepId };
