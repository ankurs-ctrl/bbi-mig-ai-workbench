"use client";
import { sttmSelectTablesTitleSx } from '@/features/sttm/layout/sttm-sidebar-text-styles';
import { AiaBox, AiaButton, AiaStack } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';
import React from "react";
import SourceTargetList from "./source-target-list";
import DerivedWorkspaceList from "./derived-workspace-list";

import { AddIcon } from '@/utils/icons';
import { SttmSidebarSectionIcon } from '@/features/sttm/layout/sttm-sidebar-icons';
import { CAPTION_SX, textStyleCssVars, TYPOGRAPHY_TOKENS } from '@/config/typography-tokens';

import { useSttmBuilderContext } from "@/features/sttm/context/sttm-builder-context";
import { AiaSearchbox } from "@/components/ui/aia-searchbox";
import { AddDerivedModal } from "./add-derived-modal";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";
import {
  parseDerivedWorkspaceDragPayload,
  parseWorkspaceDragPayload,
} from "./source-workspace-dnd";
import { useWorkspaceListSelection } from "./use-workspace-list-selection";
import { useDirectTableSelection } from "./use-direct-table-selection";
import {
  WorkspaceRemoveConfirmDialog,
  type WorkspaceRemoveMode,
} from "./workspace-remove-confirm-dialog";
import {
  resolveSelectedSourceTables,
  resolveSelectedTargetTable,
} from "@/features/sttm/shared/sttm-selection-utils";

/** Source Tables list height before it scrolls (about 8 table cards). */
const SOURCE_TABLE_LIST_MAX_HEIGHT = 460;

const HEADER_TEXT_BUTTON_SX = {
  minWidth: 0,
  px: 0.75,
  py: 0.25,
  fontSize: "var(--aia-caption-font-size)",
  fontWeight: 600,
  textTransform: "none",
  color: "var(--aia-button-color)",
  backgroundColor: "transparent",
  boxShadow: "none",
  "&:hover": {
    backgroundColor: "color-mix(in srgb, var(--aia-button-color) 6%, transparent)",
    color: "var(--aia-button-color)",
    boxShadow: "none",
  },
} as const;

export default function SourceTargetPanel({ type }: { type: "source" | "target" | "derived" }) {
  const {
    selectAllSources,
    clearSources,
    clearTargets,
    clearDerivedSources,
    fullData,
    drivingTableId,
    addDerivedSource,
    pendingDerivedSourceDraft,
    derivedSourceDraftRequested,
    acknowledgePendingDerivedSourceDraft,
    dismissPendingDerivedSourceDraft,
    sources,
    targets,
    derivedSources,
    toggleSource,
    selectTarget,
    toggleDerivedSource,
  } = useSttmBuilderContext();
  const [isDerivedModalOpen, setIsDerivedModalOpen] = React.useState(false);
  const [searchTerm, setSearchTerm] = React.useState("");
  const [isDropActive, setIsDropActive] = React.useState(false);
  const workspaceSelection = useWorkspaceListSelection();
  const { addSources } = useDirectTableSelection();

  React.useEffect(() => {
    if (type === "derived" && derivedSourceDraftRequested && pendingDerivedSourceDraft) {
      setIsDerivedModalOpen(true);
      acknowledgePendingDerivedSourceDraft();
    }
  }, [
    acknowledgePendingDerivedSourceDraft,
    derivedSourceDraftRequested,
    pendingDerivedSourceDraft,
    type,
  ]);

  const title =
    type === "source"
      ? "Source tables"
      : type === "target"
        ? "Target tables"
        : "CTE Sources";
  const selectedCount = React.useMemo(() => {
    if (type === "derived") {
      return derivedSources.filter((source) => source.isSelected).length;
    }
    const branch = type === "source" ? fullData?.sources : fullData?.targets;
    if (type === "source") {
      return resolveSelectedSourceTables({
        sourceDatabases: branch ?? [],
        sources,
      }).length;
    }
    if (type === "target") {
      return resolveSelectedTargetTable({
        targetDatabases: branch ?? [],
        targets,
      }) ? 1 : 0;
    }
    let count = 0;
    for (const db of branch ?? []) {
      for (const sch of db.schemas ?? []) {
        for (const tbl of sch.tables ?? []) {
          if (tbl.isSelected) count += 1;
        }
      }
    }
    return count;
  }, [derivedSources, fullData, sources, targets, type]);

  const drivingTableDetails = React.useMemo(() => {
    if (type !== 'source' || !drivingTableId) return null;
    const table = resolveSelectedSourceTables({
      sourceDatabases: fullData?.sources ?? [],
      sources,
    }).find((candidate) => candidate.tableId === drivingTableId);
    if (!table) return null;
    const [dbName = "", schemaName = ""] = table.qualifiedName.split(".");
    return { dbName, schemaName, tableName: table.tableName };
  }, [fullData, drivingTableId, sources, type]);

  const showRemove = selectedCount > 0;
  const removeTourTarget =
    type === "source"
      ? TOUR_TARGETS.sttmClearAllSource
      : type === "target"
        ? TOUR_TARGETS.sttmClearAllTarget
        : TOUR_TARGETS.sttmClearAllDerived;
  // Source Tables is covered by its search and driving-table anchors.
  const panelTourTarget =
    type === "derived"
      ? TOUR_TARGETS.sttmCteSourcesPanel
      : type === "target"
        ? TOUR_TARGETS.sttmTargetTablesPanel
        : undefined;

  // One Remove button covers both scopes: picked cards when the user has
  // highlighted some, the whole panel when they have not.
  const [pendingRemoveMode, setPendingRemoveMode] = React.useState<WorkspaceRemoveMode | null>(
    null,
  );

  // Highlights are never pruned, so a card dropped from the selection tree can
  // linger in the set — toggling such an id would add it back instead.
  const removableHighlightedIds = React.useMemo(() => {
    const inWorkspace =
      type === "derived"
        ? new Set(derivedSources.filter((s) => s.isSelected).map((s) => s.id))
        : new Set(
            (type === "source" ? sources : targets)
              .filter((item) => item.isSelected)
              .map((item) => item.tableId),
          );
    return [...workspaceSelection.selectedIds].filter((id) => inWorkspace.has(id));
  }, [derivedSources, sources, targets, type, workspaceSelection.selectedIds]);

  const removeMode: WorkspaceRemoveMode =
    removableHighlightedIds.length > 0 ? "selected" : "all";

  // The target panel always holds a single table, so a count there says nothing
  // the plain label does not.
  const removeLabel =
    removeMode === "selected" && type !== "target"
      ? `Remove ${removableHighlightedIds.length} ${type === "derived" ? "CTE" : "source"}`
      : "Remove";

  const onRemoveSelected = () => {
    if (type === "source") {
      removableHighlightedIds.forEach((tableId) => toggleSource(tableId));
    } else if (type === "derived") {
      removableHighlightedIds.forEach((id) => toggleDerivedSource(id));
    } else if (removableHighlightedIds.length > 0) {
      // The target panel holds a single table, so dropping the highlighted
      // card is the same as clearing the panel.
      clearTargets();
    }
    workspaceSelection.clearSelected();
  };

  const onRemoveAll = () => {
    if (type === "source") clearSources();
    else if (type === "target") clearTargets();
    else clearDerivedSources();
    workspaceSelection.clearSelected();
  };

  const onConfirmRemove = () => {
    if (pendingRemoveMode === "selected") onRemoveSelected();
    else onRemoveAll();
    setPendingRemoveMode(null);
  };

  const resolveDraggedTableIds = React.useCallback(
    (items: NonNullable<ReturnType<typeof parseWorkspaceDragPayload>>["items"]) => {
      const branch = type === "target" ? fullData?.targets : fullData?.sources;
      const ids: string[] = [];
      for (const item of items) {
        if (item.kind === "table") {
          ids.push(item.tableId);
          continue;
        }
        if (item.kind === "database") {
          const database = branch?.find((entry) => entry.dbId === item.dbId);
          ids.push(
            ...(database?.schemas.flatMap((schema) =>
              schema.tables.map((table) => table.tableId),
            ) ?? []),
          );
          continue;
        }
        const database = branch?.find((entry) => entry.dbId === item.dbId);
        const schema = database?.schemas.find((entry) => entry.schemaId === item.schemaId);
        ids.push(...(schema?.tables.map((table) => table.tableId) ?? []));
      }
      return Array.from(new Set(ids));
    },
    [fullData, type],
  );

  const handleDrop = (event: React.DragEvent) => {
    event.preventDefault();
    setIsDropActive(false);

    if (type === "derived") {
      const payload = parseDerivedWorkspaceDragPayload(event.dataTransfer);
      for (const id of payload?.derivedSourceIds ?? []) {
        const source = derivedSources.find((item) => item.id === id);
        if (source && !source.isSelected) {
          toggleDerivedSource(id);
        }
      }
      return;
    }

    const payload = parseWorkspaceDragPayload(event.dataTransfer);
    if (!payload || payload.side !== type) return;
    const tableIds = resolveDraggedTableIds(payload.items);
    if (type === "target") {
      const firstTarget = tableIds[0];
      if (firstTarget) selectTarget(firstTarget);
      return;
    }
    addSources(tableIds);
  };

  return (
    <AiaBox
      data-tour={panelTourTarget}
      sx={{
        width: "100%",
        maxWidth: "100%",
        flex: 1,
        display: "flex",
        flexDirection: "column",
        backgroundColor: "transparent",
        p: 2,
        outline: isDropActive ? "2px dashed var(--color-primary-save)" : "none",
        outlineOffset: -4,
      }}
      onDragOver={(event) => {
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
        setIsDropActive(true);
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setIsDropActive(false);
        }
      }}
      onDrop={handleDrop}
    >
      <AiaBox
        sx={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          mt: -2,
          mx: -2,
          px: 2,
          mb: 1.5,
          minHeight: "var(--aia-workspace-section-header-min-height)",
          borderBottom: "1px solid #e5e7eb",
          gap: 2,
          overflow: "visible",
        }}
      >
        <AiaBox
          sx={{
            display: "flex",
            alignItems: "center",
            gap: 1,
            minWidth: 0,
            overflow: "visible",
          }}
        >
          <AiaBox
            sx={{
              display: "inline-flex",
              alignItems: "center",
              justifyContent: "center",
              width: 24,
              height: 24,
              flexShrink: 0,
              overflow: "visible",
              color: TYPOGRAPHY_TOKENS.cardTitle.color,
              "& .MuiSvgIcon-root": { color: "inherit" },
            }}
          >
            <SttmSidebarSectionIcon
              kind={type}
              sx={{
                fontSize: "calc(var(--aia-card-title-font-size) + 2px)",
                color: "var(--aia-card-title-color)",
                flexShrink: 0,
              }}
            />
          </AiaBox>
          <AiaText
            sx={{
              ...sttmSelectTablesTitleSx,
              textTransform: "capitalize",
              ...sttmSelectTablesTitleSx,
            }}
          >
            {title}
          </AiaText>
          <AiaText sx={{ ...CAPTION_SX, flexShrink: 0 }}>
            {selectedCount} selected
          </AiaText>
        </AiaBox>
        <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.25, flexShrink: 0 }}>
          {showRemove ? (
            <AiaButton
              data-tour={removeTourTarget}
              variant="text"
              size="small"
              onClick={() => setPendingRemoveMode(removeMode)}
              sx={HEADER_TEXT_BUTTON_SX}
            >
              {removeLabel}
            </AiaButton>
          ) : null}
          {type === "derived" ? (
            <AiaButton
              data-tour={TOUR_TARGETS.sttmAddDerived}
              size="small"
              variant="outlined"
              startIcon={<AddIcon sx={{ fontSize: 18 }} />}
              onClick={() => setIsDerivedModalOpen(true)}
              sx={{ minWidth: 0, boxShadow: "none" }}
              customBorderColor="var(--aia-state-success-color)"
              customColor="var(--aia-state-success-color)"
              customHoverBackgroundColor="var(--aia-state-success-hover-bg)"
            >
              Create CTE
            </AiaButton>
          ) : null}
        </AiaBox>
      </AiaBox>

      {/* Target Tables holds a single table, so only Source Tables needs a search. */}
      {type === "source" ? <AiaBox
        data-tour={TOUR_TARGETS.sttmSourceTablesSearch}
        sx={{
          display: "flex",
          alignItems: "stretch",
          gap: 1,
          mb: 1.25,
        }}
      >
        <AiaSearchbox
          value={searchTerm}
          onChange={setSearchTerm}
          placeholder="search tables or tags"
          sx={{ flex: 1, mb: 0 }}
        />

        {/* <AiaButton
          variant="text"
          size="small"
          startIcon={<FilterListRoundedIcon sx={{ fontSize: 18, color: "#6b7280" }} />}
          sx={filtersControlSx}
        >
          Filters
        </AiaButton> */}
      </AiaBox> : null}

      {type === "source" && (
        <AiaBox sx={{ mx: -2, borderBottom: "1px solid #eef2f7", mb: 1.5 }}>
          <AiaBox
            sx={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              pb: 1.5,
              px: 2,
              flexWrap: "wrap",
              gap: 1,
            }}
          >
            {drivingTableDetails ? (
              <AiaBox data-tour={TOUR_TARGETS.sttmDrivingTableLine} sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                <AiaText
                  sx={{
                    fontSize: 14,
                    fontWeight: 400,
                    color: "#9ca3af",
                    letterSpacing: "0.05em",
                    textTransform: "uppercase",
                  }}
                >
                  Driving table:
                </AiaText>
                <AiaText
                  sx={{
                    fontSize: 14,
                    fontWeight: 400,
                    color: "#1e293b",
                    px: 1,
                    py: 0.25,
                    borderRadius: "4px",
                  }}
                >
                  {drivingTableDetails.dbName} &bull; {drivingTableDetails.schemaName} &bull;{" "}
                  {drivingTableDetails.tableName}
                </AiaText>
              </AiaBox>
            ) : (
              <AiaBox />
            )}
          </AiaBox>
        </AiaBox>
      )}

      <AiaBox
        sx={{
          pr: 0.5,
          minHeight: type === "derived" ? 130 : undefined,
          width: "100%",
          minWidth: 0,
          flex: type === "derived" ? 1 : undefined,
          alignSelf: "stretch",
          // Source Tables can hold many tables: cap the list and scroll it, keeping the
          // title, search and driving table visible above.
          ...(type === "source"
            ? { maxHeight: SOURCE_TABLE_LIST_MAX_HEIGHT, overflowY: "auto", overflowX: "hidden" }
            : {}),
        }}
      >
        <AiaStack spacing={0.5} sx={{ width: "100%", minWidth: 0, alignItems: "stretch" }}>
          {type === "derived" ? (
            <DerivedWorkspaceList
              isSelected={workspaceSelection.isSelected}
              onSelect={workspaceSelection.handleSelect}
            />
          ) : (
            <SourceTargetList
              type={type}
              searchTerm={searchTerm}
              isSelected={workspaceSelection.isSelected}
              onSelect={workspaceSelection.handleSelect}
            />
          )}
        </AiaStack>
      </AiaBox>

      <WorkspaceRemoveConfirmDialog
        open={pendingRemoveMode !== null}
        kind={type}
        mode={pendingRemoveMode ?? "all"}
        count={
          pendingRemoveMode === "selected" ? removableHighlightedIds.length : selectedCount
        }
        onClose={() => setPendingRemoveMode(null)}
        onConfirm={onConfirmRemove}
      />

      {type === "derived" && (
        <AddDerivedModal
          isOpen={isDerivedModalOpen}
          onClose={() => setIsDerivedModalOpen(false)}
          draftSource={pendingDerivedSourceDraft}
          onConfirm={(source) => {
            addDerivedSource(source);
            dismissPendingDerivedSourceDraft();
            setIsDerivedModalOpen(false);
          }}
        />
      )}
    </AiaBox>
  );
}
