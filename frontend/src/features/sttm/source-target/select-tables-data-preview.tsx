"use client";

import { useMemo, useState, type MouseEvent } from "react";
import {
  AiaBox,
  AiaButton,
  AiaCheckbox,
  AiaCircularProgress,
  AiaPaper,
  AiaPopover,
  AiaTableBody,
  AiaTableCellPrimitive,
  AiaTableHead,
  AiaTablePrimitive,
  AiaTableRowPrimitive,
} from "@/components/ui";
import { AiaText } from "@/components/ui/aia-text";
import { BODY_SX, CARD_TITLE_SX } from "@/config/typography-tokens";
import { FilterAltOutlinedIcon } from "@/utils/icons";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";

type SelectTablesDataPreviewProps = {
  hasTables: boolean;
  loading: boolean;
  error: string | null;
  result: {
    columns: Array<{ name: string; dataType: string }>;
    rows: Array<Record<string, unknown>>;
  } | null;
  onOpenQueryPreview?: () => void;
};

function previewValue(value: unknown): string {
  if (value == null) return "NULL";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

const COLUMN_MIN_WIDTH = 96;
const COLUMN_MAX_WIDTH = 420;
const CELL_PADDING = 36;

/**
 * Picks a width for each column from its longest header or value, so short
 * columns stay narrow and long ones are capped and wrap.
 */
function columnWidth(column: { name: string; dataType: string }, rows: Array<Record<string, unknown>>): number {
  let valueChars = 0;
  for (const row of rows) {
    valueChars = Math.max(valueChars, previewValue(row[column.name]).length);
  }
  const content = Math.max(column.name.length * 8.6, column.dataType.length * 6.4, valueChars * 7.2);
  return Math.round(Math.min(COLUMN_MAX_WIDTH, Math.max(COLUMN_MIN_WIDTH, content + CELL_PADDING)));
}

/** Select Tables' Data Preview tab, laid out like the Mapping screen's Result preview. */
export function SelectTablesDataPreview({
  hasTables,
  loading,
  error,
  result,
  onOpenQueryPreview,
}: SelectTablesDataPreviewProps) {
  // Columns the user unticked. Every column starts shown, and a new run keeps
  // the choice for columns with the same name.
  const [hiddenColumns, setHiddenColumns] = useState<ReadonlySet<string>>(() => new Set());
  const [columnMenuAnchor, setColumnMenuAnchor] = useState<HTMLElement | null>(null);
  const allColumns = useMemo(() => result?.columns ?? [], [result]);
  const shownColumns = useMemo(
    () => allColumns.filter((column) => !hiddenColumns.has(column.name)),
    [allColumns, hiddenColumns],
  );
  const columnWidths = useMemo(() => {
    const rows = result?.rows ?? [];
    return new Map(allColumns.map((column) => [column.name, columnWidth(column, rows)]));
  }, [allColumns, result]);
  const allShown = shownColumns.length === allColumns.length;
  const noneShown = shownColumns.length === 0;

  const setColumnShown = (name: string, shown: boolean) => {
    setHiddenColumns((previous) => {
      const next = new Set(previous);
      if (shown) next.delete(name);
      else next.add(name);
      return next;
    });
  };
  const setAllShown = (shown: boolean) => {
    setHiddenColumns(shown ? new Set() : new Set(allColumns.map((column) => column.name)));
  };

  return (
    <AiaBox
      data-tour={TOUR_TARGETS.sttmSelectTablesDataPreviewPanel}
      sx={{ flex: 1, width: "100%", minWidth: 0, minHeight: 0, overflow: "auto", p: 2, backgroundColor: "#fff" }}
    >
      <AiaPaper
        elevation={0}
        sx={{ border: "1px solid #e5e7eb", borderRadius: 3, overflow: "hidden", width: "100%" }}
      >
        <AiaBox
          sx={{
            px: 2,
            py: 1.5,
            borderBottom: "1px solid #e5e7eb",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <AiaText sx={CARD_TITLE_SX}>Result preview</AiaText>
          <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
            {!loading && !error && allColumns.length ? (
              <AiaButton
                data-tour={TOUR_TARGETS.sttmDataPreviewColumns}
                variant="outlined"
                size="small"
                startIcon={<FilterAltOutlinedIcon sx={{ fontSize: 17 }} />}
                customColor="#334155"
                customBorderColor="#cbd5e1"
                aria-haspopup="true"
                aria-expanded={Boolean(columnMenuAnchor)}
                onClick={(event: MouseEvent<HTMLElement>) => setColumnMenuAnchor(event.currentTarget)}
                sx={{ textTransform: "none", boxShadow: "none" }}
              >
                Columns ({shownColumns.length}/{allColumns.length})
              </AiaButton>
            ) : null}
            <AiaText sx={{ fontSize: "0.76rem", color: "#64748b" }}>
              {result?.rows.length ?? 0} sample rows
            </AiaText>
          </AiaBox>
        </AiaBox>
        <AiaPopover
          open={Boolean(columnMenuAnchor)}
          anchorEl={columnMenuAnchor}
          onClose={() => setColumnMenuAnchor(null)}
          anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
          transformOrigin={{ vertical: "top", horizontal: "right" }}
        >
          <AiaBox role="group" aria-label="Columns to show" sx={{ width: 280, py: 0.75 }}>
            <AiaBox
              component="label"
              sx={{ display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 0.5, cursor: "pointer", borderBottom: "1px solid #eef2f7" }}
            >
              <AiaCheckbox
                checked={allShown}
                indeterminate={!allShown && !noneShown}
                checkHandler={setAllShown}
                ariaLabel="Select all columns"
                uncheckedColor="#94a3b8"
                checkedColor="var(--color-primary)"
              />
              <AiaText sx={{ fontSize: "0.82rem", fontWeight: 700, color: "#0f172a" }}>Select all</AiaText>
            </AiaBox>
            <AiaBox sx={{ maxHeight: 320, overflowY: "auto", overflowX: "hidden", py: 0.5 }}>
              {allColumns.map((column) => (
                <AiaBox
                  key={column.name}
                  component="label"
                  sx={{ display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 0.25, cursor: "pointer", "&:hover": { bgcolor: "#f8fafc" } }}
                >
                  <AiaCheckbox
                    checked={!hiddenColumns.has(column.name)}
                    checkHandler={(checked) => setColumnShown(column.name, checked)}
                    ariaLabel={`Show column ${column.name}`}
                    uncheckedColor="#94a3b8"
                    checkedColor="var(--color-primary)"
                  />
                  <AiaText
                    title={column.name}
                    sx={{ fontSize: "0.82rem", color: "#0f172a", minWidth: 0, flex: 1, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}
                  >
                    {column.name}
                  </AiaText>
                </AiaBox>
              ))}
            </AiaBox>
          </AiaBox>
        </AiaPopover>
        {loading ? (
          <AiaBox sx={{ display: "flex", flexDirection: "column", justifyContent: "center", alignItems: "center", py: 8, gap: 1.5 }}>
            <AiaCircularProgress size={32} />
            <AiaText sx={{ fontSize: "0.88rem", color: "#475569", fontWeight: 500 }}>
              Running the query in Snowflake…
            </AiaText>
          </AiaBox>
        ) : error ? (
          <AiaBox sx={{ p: 2.5 }}>
            <AiaText sx={{ fontSize: "0.82rem", color: "#b91c1c", overflowWrap: "anywhere" }}>{error}</AiaText>
            <AiaButton
              variant="outlined"
              size="medium"
              customColor="var(--color-primary)"
              customBorderColor="var(--color-primary)"
              data-tour={TOUR_TARGETS.sttmDataPreviewGoToSql}
              sx={{ mt: 1.5 }}
              onClick={onOpenQueryPreview}
            >
              Go to SQL
            </AiaButton>
          </AiaBox>
        ) : !result ? (
          <AiaBox sx={{ p: 2.5 }}>
            <AiaText sx={BODY_SX}>
              {hasTables
                ? "Validate the query first to preview actual sample rows."
                : "Select source tables in the Select Tables tab to build a query."}
            </AiaText>
            {hasTables ? (
              <AiaButton
                variant="outlined"
                size="medium"
                customColor="var(--color-primary)"
                customBorderColor="var(--color-primary)"
                data-tour={TOUR_TARGETS.sttmDataPreviewGoToSql}
                sx={{ mt: 1.5 }}
                onClick={onOpenQueryPreview}
              >
                Go to SQL
              </AiaButton>
            ) : null}
          </AiaBox>
        ) : !result.columns.length ? (
          <AiaBox sx={{ p: 2.5 }}>
            <AiaText sx={{ fontSize: "0.82rem", color: "#64748b" }}>
              The query is valid but did not return a preview schema.
            </AiaText>
          </AiaBox>
        ) : result.rows.length === 0 ? (
          <AiaBox sx={{ p: 2.5 }}>
            <AiaText sx={{ fontSize: "0.82rem", color: "#64748b" }}>
              The query ran successfully, but it returned 0 preview rows.
            </AiaText>
            <AiaText sx={{ fontSize: "0.76rem", color: "#94a3b8", mt: 0.75, lineHeight: 1.5 }}>
              This usually means the current joins or filters did not match any sample rows yet.
            </AiaText>
          </AiaBox>
        ) : (
          <AiaBox sx={{ p: 2 }}>
            <AiaPaper variant="outlined" sx={{ borderRadius: 2, overflow: "hidden" }}>
              <AiaBox sx={{ px: 2, py: 1.25, borderBottom: "1px solid #e5e7eb", bgcolor: "#f8fafc" }}>
                <AiaText sx={{ fontSize: "0.82rem", fontWeight: 800 }}>Sample rows</AiaText>
                <AiaText sx={{ mt: 0.4, fontSize: "0.72rem", color: "#64748b" }}>
                  {allShown
                    ? `${allColumns.length} columns`
                    : `${shownColumns.length} of ${allColumns.length} columns shown`}
                  {" · values come from running the query in Snowflake."}
                </AiaText>
              </AiaBox>
              {noneShown ? (
                <AiaText sx={{ p: 2, fontSize: "0.82rem", color: "#64748b" }}>
                  No columns selected. Use Columns to choose which columns to show.
                </AiaText>
              ) : (
              <AiaBox sx={{ overflow: "auto" }}>
                <AiaTablePrimitive size="small" stickyHeader>
                  <AiaTableHead>
                    <AiaTableRowPrimitive>
                      <AiaTableCellPrimitive sx={{ width: 52, fontWeight: 800 }}>#</AiaTableCellPrimitive>
                      {shownColumns.map((column) => (
                        <AiaTableCellPrimitive
                          key={column.name}
                          sx={{ minWidth: columnWidths.get(column.name), fontWeight: 800, verticalAlign: "top", overflowWrap: "anywhere" }}
                        >
                          {column.name}
                          <AiaText component="span" sx={{ display: "block", fontSize: "0.7rem", fontWeight: 400, color: "#94a3b8" }}>
                            {column.dataType}
                          </AiaText>
                        </AiaTableCellPrimitive>
                      ))}
                    </AiaTableRowPrimitive>
                  </AiaTableHead>
                  <AiaTableBody>
                    {result.rows.map((row, rowIndex) => (
                      <AiaTableRowPrimitive key={rowIndex} hover>
                        <AiaTableCellPrimitive sx={{ fontSize: "0.8rem", color: "#64748b", verticalAlign: "top" }}>{rowIndex + 1}</AiaTableCellPrimitive>
                        {shownColumns.map((column) => (
                          <AiaTableCellPrimitive
                            key={`${rowIndex}:${column.name}`}
                            sx={{
                              fontSize: "0.82rem",
                              color: "var(--aia-text-color)",
                              verticalAlign: "top",
                              minWidth: columnWidths.get(column.name),
                              maxWidth: columnWidths.get(column.name),
                            }}
                          >
                            {/* Long values wrap within the column and scroll after a few lines. */}
                            <AiaBox
                              sx={{ maxHeight: 140, overflowY: "auto", whiteSpace: "pre-wrap", overflowWrap: "anywhere", lineHeight: 1.45 }}
                            >
                              {previewValue(row[column.name])}
                            </AiaBox>
                          </AiaTableCellPrimitive>
                        ))}
                      </AiaTableRowPrimitive>
                    ))}
                  </AiaTableBody>
                </AiaTablePrimitive>
              </AiaBox>
              )}
            </AiaPaper>
          </AiaBox>
        )}
      </AiaPaper>
    </AiaBox>
  );
}
