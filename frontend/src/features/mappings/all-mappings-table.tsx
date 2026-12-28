"use client";
import {
  AiaBox,
  AiaButton,
  AiaIconButton,
  AiaTableBody,
  AiaTableCellPrimitive,
  AiaTableContainer,
  AiaTableHead,
  AiaTablePrimitive,
  AiaTableRowPrimitive,
  AiaTooltip,
} from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';
import CircularProgress from '@mui/material/CircularProgress';

import {
  EastRoundedIcon,
  TerminalRoundedIcon,
  GridOnRoundedIcon,
} from '@/utils/icons';

import AdminResourceActions from '@/features/administration/resources/AdminResourceActions';
import type { AllMappingListItem, MappingPerson } from "./all-mappings-data";
import MappingStatusBadge from "./mapping-status-badge";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";
import {
  mappingsBodyCellSx,
  mappingsBodyEmphasisSx,
  mappingsHeaderCellSx,
  mappingsMutedTextSx,
} from "./mappings-ui-styles";

const TABLE_COLUMNS = [
  { key: "index", label: "#", align: "left" as const },
  { key: "mapping", label: "MAPPING", align: "left" as const, tourTarget: TOUR_TARGETS.mappingsColumnMapping },
  { key: "aiSummary", label: "AI SUMMARY", align: "left" as const, tourTarget: TOUR_TARGETS.mappingsColumnAiSummary },
  { key: "createdBy", label: "CREATED BY", align: "left" as const, tourTarget: TOUR_TARGETS.mappingsColumnCreatedBy },
  { key: "lastModifiedBy", label: "LAST MODIFIED BY", align: "left" as const },
  { key: "open", label: "ACTIONS", align: "right" as const },
];

const mappingsTableContainerSx = {
  maxHeight: "calc(100vh - 320px)",
  overflow: "auto",
  "& table": {
    minWidth: 960,
  },
  "& .MuiTableCell-root": {
    borderBottom: "1px solid #edf2f7",
    py: 1.5,
    px: 1.5,
    verticalAlign: "top",
    ...mappingsBodyCellSx,
    // Long names without spaces wrap inside their own column instead of running into the next one.
    overflowWrap: "anywhere",
  },
  "& .MuiTableHead-root .MuiTableCell-root": {
    borderBottom: "1px solid #e5e7eb",
    py: 1.25,
    ...mappingsHeaderCellSx,
    whiteSpace: "nowrap",
    backgroundColor: "#fafafa",
    position: "sticky",
    top: 0,
    zIndex: 1,
  },
} as const;

type AllMappingsTableProps = {
  rows: AllMappingListItem[];
  onOpen: (item: AllMappingListItem) => void;
  onUploadSql: (item: AllMappingListItem) => void;
  onUploadExcel: (item: AllMappingListItem) => void;
  isLoading?: boolean;
  /** The mappings could not be loaded: say so instead of "No saved mappings found". */
  loadFailed?: boolean;
};

/** Who, then when — the same layout as the projects table. */
function PersonCell({ person }: { person: MappingPerson }) {
  return (
    <AiaBox sx={{ minWidth: 0 }}>
      <AiaText sx={mappingsBodyEmphasisSx}>{person.name}</AiaText>
      <AiaText sx={{ ...mappingsMutedTextSx, whiteSpace: "nowrap" }}>{person.timestamp}</AiaText>
    </AiaBox>
  );
}

export default function AllMappingsTable({ rows, onOpen, onUploadSql, onUploadExcel, isLoading = false, loadFailed = false }: AllMappingsTableProps) {
  return (
    <AiaTableContainer sx={mappingsTableContainerSx}>
      <AiaTablePrimitive size="small" stickyHeader>
        <AiaTableHead>
          <AiaTableRowPrimitive>
            {TABLE_COLUMNS.map((column) => (
              <AiaTableCellPrimitive
                key={column.key}
                align={column.align}
                data-tour={column.tourTarget}
              >
                {column.label}
              </AiaTableCellPrimitive>
            ))}
          </AiaTableRowPrimitive>
        </AiaTableHead>
        <AiaTableBody>
          {isLoading ? (
            <AiaTableRowPrimitive>
              <AiaTableCellPrimitive colSpan={TABLE_COLUMNS.length}>
                <AiaBox
                  role="status"
                  aria-label="Loading mappings"
                  sx={{ minHeight: 176, display: "flex", alignItems: "center", justifyContent: "center", gap: 1.25 }}
                >
                  <CircularProgress size={20} thickness={4.5} />
                  <AiaText sx={{ color: "#64748B", fontSize: 13, fontWeight: 600 }}>
                    Loading mappings...
                  </AiaText>
                </AiaBox>
              </AiaTableCellPrimitive>
            </AiaTableRowPrimitive>
          ) : rows.length === 0 ? (
            <AiaTableRowPrimitive>
              <AiaTableCellPrimitive colSpan={TABLE_COLUMNS.length}>
                <AiaBox sx={{ py: 6, textAlign: "center" }}>
                  <AiaText sx={{ color: "#6B7280", fontSize: 14, fontWeight: 600 }}>
                    {loadFailed ? "The mappings could not be loaded." : "No saved mappings found."}
                  </AiaText>
                  <AiaText sx={{ color: "#9CA3AF", fontSize: 13, mt: 0.75 }}>
                    {loadFailed ? "Use Retry above to load them again." : "Create or publish an STTM to see it here."}
                  </AiaText>
                </AiaBox>
              </AiaTableCellPrimitive>
            </AiaTableRowPrimitive>
          ) : (
            rows.map((item, rowIndex) => (
            <AiaTableRowPrimitive
              key={item.id}
              hover
              // The whole row opens the mapping.
              onClick={() => onOpen(item)}
              sx={{ cursor: "pointer" }}
            >
              <AiaTableCellPrimitive sx={{ width: 40, whiteSpace: "nowrap", overflowWrap: "normal", ...mappingsMutedTextSx }}>
                {item.index}
              </AiaTableCellPrimitive>

              <AiaTableCellPrimitive sx={{ minWidth: 200 }}>
                  <AiaBox className="min-w-0">
                    <AiaText sx={{ ...mappingsBodyEmphasisSx, textTransform: "uppercase" }}>
                      {item.name}
                    </AiaText>
                    <AiaText className="mt-0.5" sx={mappingsBodyCellSx}>
                      {item.qualifiedName}
                    </AiaText>
                    <AiaBox className="mt-1.5 flex flex-wrap items-center gap-2">
                      <MappingStatusBadge status={item.status} />
                      <AiaText sx={mappingsMutedTextSx}>
                        {item.projectName}
                      </AiaText>
                    </AiaBox>
                  </AiaBox>
              </AiaTableCellPrimitive>

              <AiaTableCellPrimitive sx={{ minWidth: 200, maxWidth: 400 }}>
                <AiaText sx={mappingsBodyCellSx}>{item.aiSummary}</AiaText>
              </AiaTableCellPrimitive>

              <AiaTableCellPrimitive sx={{ minWidth: 150 }}>
                <PersonCell person={item.createdBy} />
              </AiaTableCellPrimitive>

              <AiaTableCellPrimitive sx={{ minWidth: 150 }}>
                <PersonCell person={item.lastModifiedBy} />
              </AiaTableCellPrimitive>

              <AiaTableCellPrimitive
                align="right"
                sx={{ whiteSpace: "nowrap", overflowWrap: "normal" }}
                // Buttons here do their own thing; they must not also open the row.
                onClick={(event) => event.stopPropagation()}
              >
                <AdminResourceActions kind="mapping" id={item.id} name={item.name}/>
                <AiaButton
                  variant="text"
                  size="small"
                  startIcon={<TerminalRoundedIcon />}
                  onClick={() => onUploadSql(item)}
                  disabled={item.status !== "Draft"}
                >
                  SQL
                </AiaButton>
                <AiaButton
                  variant="text"
                  size="small"
                  startIcon={<GridOnRoundedIcon />}
                  onClick={() => onUploadExcel(item)}
                  disabled={item.status !== "Draft"}
                >
                  Excel
                </AiaButton>
                {/* Same blue Open arrow as the Projects table. */}
                <AiaTooltip title="Open">
                  <AiaIconButton
                    size="small"
                    aria-label={`Open ${item.name}`}
                    data-tour={rowIndex === 0 ? TOUR_TARGETS.mappingsOpenButton : undefined}
                    onClick={() => onOpen(item)}
                    sx={{ color: "#2563EB" }}
                  >
                    <EastRoundedIcon fontSize="small" />
                  </AiaIconButton>
                </AiaTooltip>
              </AiaTableCellPrimitive>
            </AiaTableRowPrimitive>
            ))
          )}
        </AiaTableBody>
      </AiaTablePrimitive>
    </AiaTableContainer>
  );
}
