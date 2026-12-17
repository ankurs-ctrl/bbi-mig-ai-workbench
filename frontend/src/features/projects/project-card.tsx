"use client";
import { AiaBox, AiaIconButton, AiaPaper, AiaTooltip } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';

import {
  FolderOutlinedIcon,
  EastRoundedIcon,
} from '@/utils/icons';

import AdminResourceActions from '@/features/administration/resources/AdminResourceActions';
import type { ProjectItem } from "./projects-data";
import ProjectCardMeta from "./project-card-meta";
import ProjectDescription from "./project-description";
import ProjectProgressBar from "./project-progress-bar";
import ProjectStatusBadge from "./project-status-badge";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";

type ProjectCardProps = {
  project: ProjectItem;
  onClick: () => void;
  isTourAnchor?: boolean;
};

export default function ProjectCard({
  project,
  onClick,
  isTourAnchor = false,
}: ProjectCardProps) {
  const tourTarget = (target: string) => (isTourAnchor ? target : undefined);

  return (
    <AiaPaper
      elevation={0}
      onClick={onClick}
      data-tour={tourTarget(TOUR_TARGETS.projectsCard)}
      sx={{
        cursor: "pointer",
        width: "100%",
        borderRadius: "12px",
        border: "1px solid #E5E7EB",
        borderTop: `4px solid ${project.themeBorder}`,
        overflow: "hidden",
        bgcolor: "#FFFFFF",
        boxShadow: "0 1px 2px rgba(15, 23, 42, 0.04)",
        transition: "box-shadow 120ms ease, border-color 120ms ease",
        "&:hover": {
          boxShadow: "0 8px 24px rgba(15, 23, 42, 0.08)",
          borderColor: "#D1D5DB",
        },
      }}
    >
      <AiaBox sx={{ p: 2 }}>
        <AiaBox sx={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 1.5 }}>
          <AiaBox sx={{ display: "flex", alignItems: "flex-start", gap: 1.25, minWidth: 0, flex: 1 }}>
            <AiaBox
              sx={{
                width: 40,
                height: 40,
                borderRadius: "10px",
                bgcolor: project.themeBg,
                color: project.themeColor,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                flexShrink: 0,
              }}
            >
              <FolderOutlinedIcon sx={{ fontSize: 20 }} />
            </AiaBox>
            <AiaBox sx={{ minWidth: 0 }}>
              <AiaText title={project.name} sx={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: 15, fontWeight: 700, color: "var(--aia-text-color)", lineHeight: 1.25 }}>
                {project.name}
              </AiaText>
              <ProjectDescription
                text={project.description}
                sx={{
                  mt: 0.5,
                  fontSize: 12,
                  color: "#64748B",
                  lineHeight: 1.45,
                  display: "-webkit-box",
                  WebkitLineClamp: 2,
                  WebkitBoxOrient: "vertical",
                  overflow: "hidden",
                }}
              />
            </AiaBox>
          </AiaBox>
          <AiaBox sx={{ display: "flex", alignItems: "center", gap: 0.25, ml: "auto", flexShrink: 0 }}>
            <AdminResourceActions kind="project" id={project.id} name={project.name}/>
            {/* Same Open action as the projects table. */}
            <AiaTooltip title="Open">
              <AiaIconButton
                size="small"
                aria-label={`Open ${project.name}`}
                onClick={(event) => {
                  event.stopPropagation();
                  onClick();
                }}
                sx={{ color: "#2563EB" }}
              >
                <EastRoundedIcon fontSize="small" />
              </AiaIconButton>
            </AiaTooltip>
          </AiaBox>
        </AiaBox>

        <AiaBox sx={{ mt: 1.75 }} data-tour={tourTarget(TOUR_TARGETS.projectsCardCoverage)}>
          <ProjectProgressBar percent={project.coveragePercent} barColor={project.coverageBarColor} />
        </AiaBox>

        <AiaBox
          data-tour={tourTarget(TOUR_TARGETS.projectsCardStatus)}
          sx={{ mt: 1.5, display: "flex", flexWrap: "wrap", gap: 0.75 }}
        >
          <ProjectStatusBadge
            variant="mappings"
            label={`${project.totalMappings} mapping${project.totalMappings === 1 ? "" : "s"}`}
          />
          {project.completeCount > 0 ? (
            <ProjectStatusBadge
              variant="complete"
              label={`${project.completeCount} complete`}
            />
          ) : null}
          {project.partialCount > 0 ? (
            <ProjectStatusBadge
              variant="partial"
              label={`${project.partialCount} partial`}
            />
          ) : null}
          {project.draftCount > 0 ? (
            <ProjectStatusBadge variant="draft" label={`${project.draftCount} draft`} />
          ) : null}
        </AiaBox>
      </AiaBox>

      <AiaBox
        data-tour={tourTarget(TOUR_TARGETS.projectsCardMeta)}
        sx={{
          display: "flex",
          gap: 2,
          px: 2,
          py: 1.5,
          borderTop: "1px solid #F1F5F9",
          bgcolor: "#FAFBFC",
        }}
      >
        <ProjectCardMeta label="CREATED BY" person={project.createdBy} />
        <ProjectCardMeta label="LAST MODIFIED BY" person={project.lastModifiedBy} />
      </AiaBox>
    </AiaPaper>
  );
}
