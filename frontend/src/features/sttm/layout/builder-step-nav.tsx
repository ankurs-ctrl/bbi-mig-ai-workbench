"use client";
import { useEffect, useRef, useState } from "react";
import { AiaBox, AiaIcon } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';

import { KeyboardArrowRightRoundedIcon } from '@/utils/icons';
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";

export type BuilderStepId = 1 | 2 | 3;

export const BUILDER_STEPS: Array<{ id: BuilderStepId; label: string }> = [
  { id: 1, label: "Select Tables" },
  { id: 2, label: "Map · Transform · Validate" },
  { id: 3, label: "Final Mapping & Summary" },
];

type BuilderStepNavProps = {
  currentStep: BuilderStepId;
  onStepChange?: (step: BuilderStepId) => void;
  tone?: "default" | "header";
  /** Steps centred in their area (the light step bar). */
  centered?: boolean;
};

const STEP_CIRCLE_SIZE = 20;
const STEP_TEXT_COLOR = "#64748b";
const STEP_NUMBER_BORDER = "#64748b";
const STEP_NUMBER_BACKGROUND = "#64748b26";
const STEP_NUMBER_ACTIVE_BORDER = "#64748b00";
const STEP_NUMBER_ACTIVE_BACKGROUND = "#64748b6e";
const STEP_SEPARATOR_SIZE = 22;

function StepSeparator({ tone }: { tone: "default" | "header" }) {
  return (
    <AiaBox
      aria-hidden
      sx={{
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        width: STEP_SEPARATOR_SIZE,
        height: STEP_SEPARATOR_SIZE,
        flexShrink: 0,
      }}
    >
      <AiaIcon
        component={KeyboardArrowRightRoundedIcon}
        inheritViewBox
        sx={{
          fontSize: STEP_SEPARATOR_SIZE,
          width: STEP_SEPARATOR_SIZE,
          height: STEP_SEPARATOR_SIZE,
          color: tone === "header" ? "var(--color-header-text)" : STEP_TEXT_COLOR,
          opacity: tone === "header" ? 0.55 : 1,
        }}
      />
    </AiaBox>
  );
}

function StepNumberCircle({
  stepId,
  active,
  completed,
  tone,
}: {
  stepId: number;
  active: boolean;
  completed: boolean;
  tone: "default" | "header";
}) {
  const headerText = "var(--color-header-text)";

  return (
    <AiaBox
      sx={{
        width: STEP_CIRCLE_SIZE,
        height: STEP_CIRCLE_SIZE,
        borderRadius: "999px",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        flexShrink: 0,
        border:
          tone === "header"
            ? active
              ? "1px solid rgba(255,255,255,0.45)"
              : "1px solid rgba(255,255,255,0.28)"
            : active
              ? `1px solid ${STEP_NUMBER_ACTIVE_BORDER}`
              : `1px solid ${STEP_NUMBER_BORDER}`,
        backgroundColor:
          tone === "header"
            ? active
              ? "rgba(255,255,255,0.18)"
              : "rgba(255,255,255,0.08)"
            : active
              ? STEP_NUMBER_ACTIVE_BACKGROUND
              : STEP_NUMBER_BACKGROUND,
        color:
          tone === "header"
            ? headerText
            : active
              ? "#ffffff"
              : completed
                ? "#475569"
                : STEP_TEXT_COLOR,
        opacity: tone === "header" && !active && !completed ? 0.72 : 1,
      }}
    >
      <AiaText
        component="span"
        sx={{
          fontSize: "10px",
          fontWeight: 600,
          lineHeight: 1,
          display: "block",
          transform: "translateY(0.5px)",
        }}
      >
        {stepId}
      </AiaText>
    </AiaBox>
  );
}

export function BuilderStepNav({
  currentStep,
  onStepChange,
  tone = "default",
  centered = false,
}: BuilderStepNavProps) {
  const headerText = "var(--color-header-text)";
  // A narrow header first shortens the labels with "…". If even the shortened
  // labels do not fit, the other steps show only their number (compact).
  const navRef = useRef<HTMLDivElement | null>(null);
  const [compact, setCompact] = useState(false);
  // The width at which the shortened labels stopped fitting. Centred steps size to
  // their contents, so their room is judged by the whole bar around them.
  const compactBelowWidth = useRef(0);
  useEffect(() => {
    const nav = navRef.current;
    const room = centered ? nav?.parentElement ?? nav : nav;
    if (!nav || !room || typeof ResizeObserver === "undefined") return;
    const check = () => {
      if (!compact) {
        // A step whose contents are wider than its slot would overlap its neighbour.
        const overflowing = nav.scrollWidth > nav.clientWidth + 1 || Array.from(nav.children).some(
          (step) => step.scrollWidth > step.clientWidth + 1,
        );
        if (overflowing) {
          compactBelowWidth.current = room.clientWidth;
          setCompact(true);
        }
      } else if (room.clientWidth > compactBelowWidth.current + 8) {
        setCompact(false);
      }
    };
    check();
    const observer = new ResizeObserver(check);
    observer.observe(room);
    if (room !== nav) observer.observe(nav);
    return () => observer.disconnect();
  }, [centered, compact, currentStep]);

  return (
    <AiaBox
      ref={navRef}
      data-tour={TOUR_TARGETS.sttmStepper}
      // Takes the free space in the header, so its width is the room available;
      // centred, it sits in the middle of the light step bar.
      sx={{
        display: "flex", alignItems: "center", gap: 0.75, minWidth: 0,
        ...(centered ? { justifyContent: "center" } : { flex: "1 1 0" }),
      }}
    >
      {BUILDER_STEPS.map((step, index) => {
        const active = currentStep === step.id;
        const completed = currentStep > step.id;
        const showLabel = active || !compact;

        return (
          <AiaBox
            key={step.id}
            // Labels shrink and end in "…" rather than spill over the next items;
            // the current step shrinks least. Number-only steps never shrink.
            sx={{
              display: "flex", alignItems: "center", gap: 0.75, minWidth: 0,
              flexShrink: compact ? (active ? 1 : 0) : active ? 0.25 : 1,
            }}
          >
            {index > 0 ? <StepSeparator tone={tone} /> : null}
            <AiaBox
              onClick={() => onStepChange?.(step.id)}
              title={step.label}
              sx={{
                display: "flex",
                alignItems: "center",
                gap: 0.85,
                px: active ? 1.5 : 0,
                py: active ? 0.7 : 0,
                borderRadius: "999px",
                backgroundColor:
                  tone === "header"
                    ? active
                      ? "rgba(255,255,255,0.14)"
                      : "transparent"
                    : active
                      ? "#0f172a"
                      : "transparent",
                cursor: onStepChange ? "pointer" : "default",
                minWidth: 0,
              }}
            >
              <StepNumberCircle
                stepId={step.id}
                active={active}
                completed={completed}
                tone={tone}
              />
              {showLabel ? <AiaText
                sx={{
                  fontSize: "13px",
                  fontWeight: active ? 600 : 400,
                  letterSpacing: "0.25px",
                  lineHeight: 1.2,
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  // Keep a few letters before the "…" so each step stays recognisable.
                  minWidth: "3.2em",
                  color:
                    tone === "header"
                      ? headerText
                      : active
                        ? "#ffffff"
                        : completed
                          ? "#475569"
                          : "#64748b",
                  opacity: tone === "header" && !active ? 0.82 : 1,
                }}
              >
                {step.label}
              </AiaText> : null}
            </AiaBox>
          </AiaBox>
        );
      })}
    </AiaBox>
  );
}
