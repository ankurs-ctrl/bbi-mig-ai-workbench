"use client";
import { AiaBox, AiaButton } from '@/components/ui';
import { AiaSearchbox } from '@/components/ui/aia-searchbox';
import CircularProgress from '@mui/material/CircularProgress';
import { AiaText } from '@/components/ui/aia-text';

import { AddRoundedIcon, GridViewRoundedIcon, TableRowsRoundedIcon } from "@/utils/icons";
import { mappingsFilterButtonSx } from '@/features/mappings/mappings-ui-styles';
import { SECTION_TITLE_SX } from '@/config/typography-tokens';
import { TOUR_TARGETS } from '@/features/tour/constants/tour-targets';

export type ProjectsView = "grid" | "table";

const VIEW_OPTIONS = [
  { value: "table" as const, label: "List", icon: <TableRowsRoundedIcon sx={{ fontSize: 16 }} /> },
  { value: "grid" as const, label: "Grid", icon: <GridViewRoundedIcon sx={{ fontSize: 16 }} /> },
];

type ProjectsHeaderProps = {
  view: ProjectsView;
  onViewChange: (view: ProjectsView) => void;
  onNewProject: () => void;
  searchQuery: string;
  onSearchChange: (value: string) => void;
  isSearching?: boolean;
};

export default function ProjectsHeader({
  view,
  onViewChange,
  onNewProject,
  searchQuery,
  onSearchChange,
  isSearching = false,
}: ProjectsHeaderProps) {
  return (
    <AiaBox
      data-tour={TOUR_TARGETS.projectsHeader}
      sx={{
        display: "flex",
        flexDirection: { xs: "column", lg: "row" },
        alignItems: { xs: "flex-start", lg: "flex-start" },
        justifyContent: "space-between",
        gap: 2,
        flexShrink: 0,
      }}
    >
      <AiaBox>
        <AiaText sx={{ ...SECTION_TITLE_SX, letterSpacing: "-0.02em" }}>
          Projects
        </AiaText>
      </AiaBox>

      <AiaBox
        sx={{
          display: "flex",
          flexDirection: { xs: "column", sm: "row" },
          alignItems: { xs: "flex-start", sm: "center" },
          gap: 1.5,
        }}
      >
        <AiaBox sx={{ position: "relative", width: { xs: "100%", sm: 380 } }}>
          <AiaSearchbox
            value={searchQuery}
            onChange={onSearchChange}
            placeholder="Search projects…"
            showSearchIcon
            clearable
            fullWidth
            sx={{ height: 36, minHeight: 36, bgcolor: "#FFFFFF", pr: isSearching ? 4.5 : undefined }}
          />
          {isSearching ? (
            <CircularProgress
              size={14}
              thickness={5}
              aria-label="Searching projects"
              sx={{ position: "absolute", right: 34, top: "50%", mt: "-7px" }}
            />
          ) : null}
        </AiaBox>
        <AiaBox role="group" aria-label="Projects view" sx={{ display: "flex", gap: 0.75 }}>
          {VIEW_OPTIONS.map((option) => (
            <AiaButton
              key={option.value}
              variant={view === option.value ? "contained" : "outlined"}
              size="small"
              aria-pressed={view === option.value}
              startIcon={option.icon}
              onClick={() => onViewChange(option.value)}
              sx={mappingsFilterButtonSx(view === option.value)}
            >
              {option.label}
            </AiaButton>
          ))}
        </AiaBox>
        <AiaButton
          variant="contained"
          color="primary"
          size="medium"
          data-tour={TOUR_TARGETS.projectsNewProject}
          startIcon={<AddRoundedIcon sx={{ fontSize: 18 }} />}
          onClick={onNewProject}
        >
          New Project
        </AiaButton>
      </AiaBox>
    </AiaBox>
  );
}
