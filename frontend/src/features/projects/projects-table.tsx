"use client";
import type { ReactNode } from 'react';
import {
  AiaBox,
  AiaIconButton,
  AiaTableBody,
  AiaTableCellPrimitive,
  AiaTableContainer,
  AiaTableHead,
  AiaTablePagination,
  AiaTablePrimitive,
  AiaTooltip,
  AiaTableRowPrimitive,
} from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';

import { EastRoundedIcon } from '@/utils/icons';

import AdminResourceActions from '@/features/administration/resources/AdminResourceActions';
import {
  mappingsBodyCellSx,
  mappingsBodyEmphasisSx,
  mappingsHeaderCellSx,
  mappingsMutedTextSx,
} from '@/features/mappings/mappings-ui-styles';
import { TOUR_TARGETS } from '@/features/tour/constants/tour-targets';
import { TYPOGRAPHY_TOKENS } from '@/config/typography-tokens';
import type { ProjectItem, ProjectPerson } from './projects-data';
import ProjectDescription from './project-description';

const TABLE_COLUMNS = [
  { key: 'project', label: 'PROJECT', align: 'left' as const },
  { key: 'totalMappings', label: 'MAPPINGS', align: 'center' as const },
  { key: 'firms', label: 'FIRM VALUES', align: 'center' as const },
  { key: 'sqlUploads', label: 'SQL UPLOADS', align: 'center' as const },
  { key: 'coverage', label: 'COVERAGE', align: 'center' as const },
  { key: 'createdBy', label: 'CREATED BY', align: 'left' as const },
  { key: 'lastModifiedBy', label: 'LAST MODIFIED BY', align: 'left' as const },
  { key: 'actions', label: 'ACTIONS', align: 'right' as const },
];

const PAGE_SIZE_OPTIONS = [10, 25, 50];

const projectsTableFrameSx = {
  mt: 2.5,
  flex: '0 1 auto',
  minHeight: 0,
  display: 'flex',
  flexDirection: 'column',
  border: '1px solid #E5E7EB',
  borderRadius: '12px',
  bgcolor: '#FFFFFF',
  overflow: 'hidden',
} as const;

const projectsTableContainerSx = {
  flex: '1 1 auto',
  minHeight: 0,
  overflow: 'auto',
  '& table': { minWidth: 1000 },
  '& .MuiTableCell-root': {
    borderBottom: '1px solid #edf2f7',
    py: 1.5,
    px: 1.25,
    verticalAlign: 'middle',
    ...mappingsBodyCellSx,
  },
  '& .MuiTableHead-root .MuiTableCell-root': {
    borderBottom: '1px solid #e5e7eb',
    py: 1.25,
    ...mappingsHeaderCellSx,
    backgroundColor: '#fafafa',
    whiteSpace: 'nowrap',
    letterSpacing: '0.04em',
    position: 'sticky',
    top: 0,
    zIndex: 1,
  },
  '& .MuiTableBody-root .MuiTableRow-root:last-of-type .MuiTableCell-root': { borderBottom: 0 },
} as const;

type ProjectsTableProps = {
  projects: ProjectItem[];
  onOpen: (project: ProjectItem) => void;
  /** Shown on the left of the pagination bar, e.g. the projects summary counts. */
  summary?: ReactNode;
  /** The server pages the list: ``projects`` is the current page and ``total`` counts every match. */
  total: number;
  page: number;
  rowsPerPage: number;
  onPageChange: (page: number) => void;
  onRowsPerPageChange: (rowsPerPage: number) => void;
  isLoading?: boolean;
};

function PersonCell({ person }: { person: ProjectPerson }) {
  return (
    <AiaBox sx={{ minWidth: 0 }}>
      <AiaText sx={{ ...mappingsBodyEmphasisSx, whiteSpace: 'nowrap' }}>{person.name}</AiaText>
      <AiaText sx={{ ...mappingsMutedTextSx, whiteSpace: 'nowrap' }}>{person.timestamp}</AiaText>
      {person.ago ? <AiaText sx={{ ...mappingsMutedTextSx, whiteSpace: 'nowrap' }}>{person.ago}</AiaText> : null}
    </AiaBox>
  );
}

/** Table layout of the projects list; the same data and actions as the project cards. */
export default function ProjectsTable({
  projects,
  onOpen,
  summary,
  total,
  page,
  rowsPerPage,
  onPageChange,
  onRowsPerPageChange,
  isLoading = false,
}: ProjectsTableProps) {
  const lastPage = Math.max(0, Math.ceil(total / rowsPerPage) - 1);
  const currentPage = Math.min(page, lastPage);
  const pageProjects = projects;

  return (
    <AiaBox data-tour={TOUR_TARGETS.projectsGrid} data-testid="projects-table" aria-busy={isLoading} sx={projectsTableFrameSx}>
      <AiaTableContainer sx={{ ...projectsTableContainerSx, opacity: isLoading ? 0.6 : 1, transition: 'opacity 120ms ease' }}>
        <AiaTablePrimitive size="small" stickyHeader>
          <AiaTableHead>
            <AiaTableRowPrimitive>
              {TABLE_COLUMNS.map((column) => (
                <AiaTableCellPrimitive key={column.key} align={column.align}>
                  {column.label}
                </AiaTableCellPrimitive>
              ))}
            </AiaTableRowPrimitive>
          </AiaTableHead>
          <AiaTableBody>
            {pageProjects.map((project, index) => {
              // Tour steps point at the first project, as they do on the first card.
              const tourTarget = (target: string) => (index === 0 ? target : undefined);
              return (
                <AiaTableRowPrimitive
                  key={project.id}
                  hover
                  data-tour={tourTarget(TOUR_TARGETS.projectsCard)}
                  // The whole row opens the project, as does the Open icon.
                  onClick={() => onOpen(project)}
                  sx={{ cursor: 'pointer' }}
                >
                  <AiaTableCellPrimitive
                    sx={{
                      minWidth: 160,
                      maxWidth: 300,
                      // The project's colour along the left and bottom edges of this cell.
                      // Inset shadows take no space, so the text stays aligned with the header.
                      boxShadow: `inset 4px 0 0 ${project.themeBorder}, inset 0 -2px 0 ${project.themeBorder}`,
                    }}
                  >
                    <AiaBox sx={{ display: 'flex', alignItems: 'flex-start', gap: 1.25, minWidth: 0 }}>
                      <AiaBox sx={{ minWidth: 0 }}>
                        <AiaText
                          title={project.name}
                          sx={{ ...mappingsBodyEmphasisSx, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                        >
                          {project.name}
                        </AiaText>
                        <ProjectDescription
                          text={project.description}
                          sx={{
                            ...mappingsMutedTextSx,
                            mt: 0.25,
                            display: '-webkit-box',
                            WebkitLineClamp: 2,
                            WebkitBoxOrient: 'vertical',
                            overflow: 'hidden',
                          }}
                        />
                      </AiaBox>
                    </AiaBox>
                  </AiaTableCellPrimitive>

                  <AiaTableCellPrimitive
                    align="center"
                    sx={{ ...mappingsBodyEmphasisSx }}
                    data-tour={tourTarget(TOUR_TARGETS.projectsCardStatus)}
                  >
                    {project.totalMappings}
                  </AiaTableCellPrimitive>

                  <AiaTableCellPrimitive align="center" sx={{ ...mappingsBodyEmphasisSx }}>
                    {project.firmValueCount}
                  </AiaTableCellPrimitive>

                  <AiaTableCellPrimitive align="center" sx={{ ...mappingsBodyEmphasisSx }}>
                    {project.sqlUploadCount}
                  </AiaTableCellPrimitive>

                  <AiaTableCellPrimitive
                    align="center"
                    sx={{ ...mappingsBodyEmphasisSx, whiteSpace: 'nowrap' }}
                    data-tour={tourTarget(TOUR_TARGETS.projectsCardCoverage)}
                  >
                    {project.coveragePercent}%
                  </AiaTableCellPrimitive>

                  <AiaTableCellPrimitive sx={{ minWidth: 140 }} data-tour={tourTarget(TOUR_TARGETS.projectsCardMeta)}>
                    <PersonCell person={project.createdBy} />
                  </AiaTableCellPrimitive>

                  <AiaTableCellPrimitive sx={{ minWidth: 140 }}>
                    <PersonCell person={project.lastModifiedBy} />
                  </AiaTableCellPrimitive>

                  <AiaTableCellPrimitive align="right" sx={{ whiteSpace: 'nowrap' }}>
                    <AiaBox
                      sx={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 0.25,
                        // Archive is shown in green in this table only.
                        '& [aria-label^="Archive"]': { color: '#16A34A' },
                      }}
                    >
                      <AdminResourceActions kind="project" id={project.id} name={project.name} />
                      <AiaTooltip title="Open">
                        <AiaIconButton
                          size="small"
                          aria-label={`Open ${project.name}`}
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpen(project);
                          }}
                          sx={{ color: '#2563EB' }}
                        >
                          <EastRoundedIcon fontSize="small" />
                        </AiaIconButton>
                      </AiaTooltip>
                    </AiaBox>
                  </AiaTableCellPrimitive>
                </AiaTableRowPrimitive>
              );
            })}
          </AiaTableBody>
        </AiaTablePrimitive>
      </AiaTableContainer>
      <AiaBox
        sx={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          columnGap: 2,
          pl: 2,
          borderTop: '1px solid #e5e7eb',
          flexShrink: 0,
        }}
      >
        {summary}
        <AiaTablePagination
          component="div"
          count={total}
          page={currentPage}
          rowsPerPage={rowsPerPage}
          rowsPerPageOptions={PAGE_SIZE_OPTIONS}
          onPageChange={(_event, next) => onPageChange(next)}
          onRowsPerPageChange={(event) => onRowsPerPageChange(Number(event.target.value))}
          sx={{
            ml: 'auto',
            borderBottom: 0,
            color: TYPOGRAPHY_TOKENS.secondaryText.color,
            '& .MuiTablePagination-toolbar': { minHeight: 44 },
            '& .MuiTablePagination-selectLabel, & .MuiTablePagination-displayedRows, & .MuiTablePagination-select': {
              fontSize: TYPOGRAPHY_TOKENS.secondaryText.fontSize,
            },
          }}
        />
      </AiaBox>
    </AiaBox>
  );
}
