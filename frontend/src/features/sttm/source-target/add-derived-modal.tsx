"use client";
import { AiaBox, AiaCheckbox, AiaCircularProgress, AiaDialog, AiaIconButton, AiaInput, AiaMenu, AiaMenuItem, AiaResizeHandle } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AddCircleIcon from '@mui/icons-material/AddCircle';
import { AIA_RESIZE_HANDLE_THICKNESS } from '@/components/ui/aia-resize-handle';
import { AllInclusiveIcon, CheckIcon, KeyIcon, LinkIcon, MoreVertIcon } from '@/utils/icons';
import { BODY_SX, CAPTION_SX, SECONDARY_TEXT_SX, TYPOGRAPHY_TOKENS, textStyleCssVars } from '@/config/typography-tokens';
import {
  MarkerType,
  type Connection,
  type Edge,
  useEdgesState,
  useNodesState,
} from "@xyflow/react";

import { dbService } from "@/services/dbService";
import { AppError } from "@/api/errors/app-error";
import api, { getApiErrorMessage } from "@/api/axiosInstance";
import { DerivedSourceConflictDialog, type DerivedSourceNameConflict } from "./derived-source-conflict-dialog";
import { bindScopeRelations, localScopeSourceTables, scopeHasIncompleteColumnCatalog, scopedPhysicalTableId, scopeProjection, scopeSelectedColumns, type QueryScope } from "./scoped-sql-editor";
import { useSttmBuilderContext } from "@/features/sttm/context/sttm-builder-context";
import { resolveSelectedSourceTables } from "@/features/sttm/shared/sttm-selection-utils";
import { useAiChatLayout } from "@/features/ai-agent/ai-chat-layout-context";
import { AiaButton } from "@/components/ui/aia-button";
import { AiaChip } from "@/components/ui/aia-chip";
import { AiaTable } from "@/components/ui/aia-table/aia-table";
import { SqlEditor, SQL_EDITOR_DERIVED_HEIGHT } from "@/components/sql";
import {
  mergeSqlCompletionCandidates,
  SQL_COMPLETION_KEYWORDS,
  SQL_FUNCTION_COMPLETIONS,
} from "@/components/sql/sql-completion";
import { FilterConditions, type RuleGroup } from "./filter-conditions";
import { JoinDefinitionsModal } from "./join-definitions-modal";
import { JoinModal } from "./join-modal";
import { joinConnectorPayload, joinOnPredicate } from "./join-predicate";
import {
  hydrateBuilderFromSql,
  suggestBusinessName,
  type ComputedColumn,
  type DetectedFunction,
  type QueryClauseSummary,
  toRootGroups,
} from "./sql-hydration";
import type { TableNodeData } from "./table-node";
import { RelationshipFlowView } from "./relationship-flow-view";
import { WorkspaceRemoveConfirmDialog } from "./workspace-remove-confirm-dialog";
import { getTableCardTheme, LINEAGE_SOURCE_ACCENTS } from "@/features/sttm/lineage/lineage-utils";
import { sttmSelectTablesTitleSx } from "@/features/sttm/layout/sttm-sidebar-text-styles";
import { formatDerivedSourceSummary } from "./derived-source-counts";
import { useTour } from "@/features/tour/engine/tour-context";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";
import {
  isTableHeaderHandle,
  resolveTableHeaderHandleId,
} from "./relationship-handles";
import {
  buildRelationshipLayout,
  mergeRelationshipNodePositions,
  RELATIONSHIP_LAYOUT_FULL,
} from "./relationship-layout";
import type {
  Column,
  DerivedSource,
  JoinConfig,
  PendingDerivedSourceDraft,
  TableMeta,
} from "@/features/sttm/types/sttm.types";

function parseRelationshipHandleId(
  handleId: string | null | undefined,
  kind: "source" | "target"
) {
  if (!handleId) return null;
  const suffix = `-${kind}`;
  if (!handleId.endsWith(suffix)) return null;
  const withoutKind = handleId.slice(0, -suffix.length);
  const columnPart = withoutKind.slice(withoutKind.lastIndexOf(".") + 1);
  return columnPart.replace(/-\d+$/, "");
}

interface AddDerivedModalProps {
  isOpen: boolean;
  onClose: () => void;
  editingSource?: DerivedSource | null;
  duplicateMode?: boolean;
  draftSource?: PendingDerivedSourceDraft | null;
  onConfirm: (source: DerivedSource) => void;
}

function tagChipPalette(tag?: string) {
  const t = (tag || "").toLowerCase();
  if (t.includes("derived")) return { tagBg: "#dcfce3", tagFg: "#166534" };
  return { tagBg: "#f1f5f9", tagFg: "#475569" };
}

function isDerivedTableMeta(table: TableMeta | undefined) {
  return table?.tag?.toLowerCase().includes("derived") ?? false;
}

/** All joins between one pair of tables, collapsed into a single canvas edge. */
type JoinPairGroup = {
  key: string;
  leftTableId: string;
  rightTableId: string;
  joins: JoinConfig[];
};

const DERIVED_SIDEBAR_SECTION_LABEL_SX = {
  ...SECONDARY_TEXT_SX,
  textTransform: "uppercase" as const,
  letterSpacing: "0.08em",
  display: "block",
} as const;

const DERIVED_MODAL_CANVAS_AREA_MIN_HEIGHT = 420;
const DERIVED_MODAL_FLOW_HOST_DEFAULT_HEIGHT = 320;

const JOIN_LEGEND = [
  { label: "INNER JOIN", bg: "#111827" },
  { label: "LEFT JOIN", bg: "#1e40af" },
  { label: "RIGHT JOIN", bg: "#0d9488" },
  { label: "FULL JOIN", bg: "#9333ea" },
] as const;

interface AvailableTableRowProps {
  table: TableMeta;
  isActive: boolean;
  isDriving: boolean;
  selectedCount: number;
  onToggle: () => void;
  onSetDriving: () => void;
}

function AvailableTableRow({
  table,
  isActive,
  isDriving,
  selectedCount,
  onToggle,
  onSetDriving,
}: AvailableTableRowProps) {
  const [anchorEl, setAnchorEl] = useState<null | HTMLElement>(null);
  const open = Boolean(anchorEl);
  const totalCols = table.colCount ?? table.columns?.length ?? 0;

  const handleMenuClick = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    setAnchorEl(event.currentTarget);
  };

  const handleMenuClose = () => {
    setAnchorEl(null);
  };

  const handleMakeDrivingTable = (event: React.MouseEvent) => {
    event.stopPropagation();
    if (!isActive) return;
    onSetDriving();
    setAnchorEl(null);
  };

  return (
    <AiaBox
      sx={{
        borderBottom: "1px solid #e2e8f0",
        py: 0.75,
      }}
    >
      <AiaBox
        sx={{
          display: "flex",
          alignItems: "flex-start",
          gap: 1,
        }}
      >
        <AiaCheckbox
          checked={isActive}
          checkHandler={onToggle}
          uncheckedColor="var(--aia-primary-bg-color)"
          checkedColor="var(--aia-primary-bg-color)"
        />
        <AiaBox sx={{ flex: 1, minWidth: 0 }}>
          <AiaBox
            sx={{
              display: "flex",
              alignItems: "center",
              gap: 0.75,
              minWidth: 0,
            }}
          >
            <AiaBox
              sx={{
                display: "flex",
                alignItems: "center",
                gap: 0.75,
                minWidth: 0,
              }}
            >
              <AiaText
                component="span"
                title={table.name}
                sx={{
                  ...BODY_SX,
                  color: TYPOGRAPHY_TOKENS.body.color,
                  display: "block",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  minWidth: 0,
                }}
              >
                {table.name}
              </AiaText>
              {isDriving ? (
                <AiaChip
                  label="Driving"
                  size="small"
                  color="warning"
                  customBackgroundColor="#fef08a"
                  customColor="#854d0e"
                  customBorderColor="#fde047"
                  sx={{
                    height: 22,
                    fontSize: 10,
                    fontWeight: 700,
                    flexShrink: 0,
                    alignSelf: "center",
                    "& .MuiChip-label": { px: 0.75, py: 0 },
                  }}
                />
              ) : null}
            </AiaBox>
            {isDerivedTableMeta(table) ? (
              <AiaChip label="CTE" size="small" color="success" sx={{ alignSelf: "center", flexShrink: 0 }} />
            ) : null}
          </AiaBox>
          <AiaText
            title={`${table.database} · ${table.schema}`}
            sx={{
              ...SECONDARY_TEXT_SX,
              color: TYPOGRAPHY_TOKENS.secondaryText.color,
              mt: 0,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {table.database} · {table.schema}
          </AiaText>
          <AiaText sx={{ ...CAPTION_SX, mt: 0 }}>
            {selectedCount}/{totalCols} cols selected for sql
          </AiaText>
        </AiaBox>
        <AiaBox sx={{ ml: 0.5, flexShrink: 0 }} onClick={(e) => e.stopPropagation()}>
          <AiaIconButton size="small" onClick={handleMenuClick} sx={{ color: "text.secondary" }}>
            <MoreVertIcon fontSize="small" />
          </AiaIconButton>
          <AiaMenu
            anchorEl={anchorEl}
            open={open}
            onClose={handleMenuClose}
            onClick={(e) => e.stopPropagation()}
            slotProps={{
              paper: {
                sx: {
                  minWidth: 160,
                  boxShadow: "0 4px 20px rgba(0,0,0,0.1)",
                  borderRadius: "8px",
                },
              },
            }}
            transformOrigin={{ horizontal: "right", vertical: "top" }}
            anchorOrigin={{ horizontal: "right", vertical: "bottom" }}
          >
            <AiaMenuItem
              onClick={handleMakeDrivingTable}
              disabled={!isActive}
              sx={{
                fontSize: "13px",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                opacity: !isActive ? 0.5 : 1,
                filter: !isActive ? "blur(0.5px)" : "none",
                textTransform: !isActive ? "uppercase" : "none",
              }}
            >
              Mark as driving table
              {isDriving ? <CheckIcon fontSize="small" sx={{ ml: 2, color: "primary.main" }} /> : null}
            </AiaMenuItem>
          </AiaMenu>
        </AiaBox>
      </AiaBox>
    </AiaBox>
  );
}

function buildAlias(table: TableMeta, index: number) {
  const base = (table.name ?? `t${index + 1}`)
    .replace(/[^A-Za-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .toLowerCase();
  return (base || `t${index + 1}`).slice(0, 18);
}

function normalizeColumns(columns: Column[] | undefined, table: TableMeta): Column[] {
  return (columns ?? []).map((column) => ({
    ...column,
    tableId: column.tableId ?? (table.id as string),
    tableName: column.tableName ?? table.name,
  }));
}

function toTableRef(tableId: string) {
  const [database, schema, table] = scopedPhysicalTableId(tableId).split(".", 3);
  return { database, schema, table };
}

function indentSqlBlock(sqlText: string) {
  return sqlText
    .split("\n")
    .map((line) => `  ${line}`)
    .join("\n");
}

function toRelationshipPayload(join: JoinConfig) {
  return {
    id: join.id,
    left_table: toTableRef(join.leftTableId as string),
    right_table: toTableRef(join.rightTableId as string),
    constraint_name: join.constraintName ?? null,
    join_type: join.joinType ?? "INNER",
    sql_predicate: join.sqlPredicate ?? null,
    source: join.source ?? "USER_DEFINED",
    locked: join.locked ?? false,
    conditions: (join.conditions ?? [])
      .filter((condition) => !!condition.leftColumn && !!condition.rightColumn)
      .map((condition) => ({
        left_column: condition.leftColumn as string,
        right_column: condition.rightColumn as string,
        operator: condition.operator ?? "=",
        ...joinConnectorPayload(condition.connector),
      })),
  };
}

function orientJoinAroundDrivingTable(
  join: JoinConfig,
  drivingTableId: string | null
): JoinConfig {
  if (!drivingTableId) {
    return join;
  }
  if (join.leftTableId === drivingTableId || join.rightTableId !== drivingTableId) {
    return join;
  }

  return {
    ...join,
    joinType: join.joinType === "LEFT" ? "RIGHT" : join.joinType === "RIGHT" ? "LEFT" : join.joinType,
    leftTableId: join.rightTableId,
    rightTableId: join.leftTableId,
    conditions: (join.conditions ?? []).map((condition) => ({
      leftColumn: condition.rightColumn,
      operator: ({ ">": "<", "<": ">", ">=": "<=", "<=": ">=" } as Record<string, string>)[condition.operator ?? "="] ?? condition.operator ?? "=",
      rightColumn: condition.leftColumn,
      ...joinConnectorPayload(condition.connector),
    })),
  };
}

function joinSignature(join: JoinConfig) {
  const rendered = (join.conditions ?? []).map((condition, index) => {
    const text = `${condition.leftColumn ?? ""}:${condition.operator ?? "="}:${condition.rightColumn ?? ""}`;
    return index > 0 && String(condition.connector ?? "").toUpperCase() === "OR" ? `${text}|OR` : text;
  });
  const conditions = (rendered.some((item) => item.endsWith("|OR")) ? rendered : [...rendered].sort()).join("|");
  return `${join.leftTableId ?? ""}->${join.rightTableId ?? ""}:${join.joinType ?? "INNER"}:${conditions}`;
}

export function AddDerivedModal({
  isOpen,
  onClose,
  editingSource,
  duplicateMode = false,
  draftSource,
  onConfirm,
}: AddDerivedModalProps) {
  const { fullData, sources, drivingTableId, relationships, sourceAttributeGroups, derivedSources, refreshAssistantSignals, relationshipCandidates, acceptRelationshipCandidate, activeProjectId, activeSttmId } = useSttmBuilderContext();
  const {
    isOpen: isAssistantOpen,
    effectiveSidebarWidth,
    isMobile,
    isTablet,
  } = useAiChatLayout();
  const { registerModalTour, startTour } = useTour();

  useEffect(() => {
    if (!isOpen) {
      registerModalTour(null);
      return;
    }
    registerModalTour("sttm-derived-table");
    return () => registerModalTour(null);
  }, [isOpen, registerModalTour]);

  const catalogTables = useMemo<TableMeta[]>(() => {
    const groupsByQualifiedName = new Map(
      sourceAttributeGroups.map((group) => [group.qualifiedName, group.columns])
    );
    const selectedTables: TableMeta[] = [];

    for (const table of resolveSelectedSourceTables({
      sourceDatabases: fullData?.sources ?? [],
      sources,
    })) {
      const qualifiedName = table.qualifiedName;
      const id = table.tableId.startsWith("sql-instance:") ? qualifiedName : table.tableId;
      if (selectedTables.some(candidate => candidate.id === id)) continue;
      const [database = "", schema = ""] = qualifiedName.split(".");
      const columns = normalizeColumns(
        table.columnItems?.length ? table.columnItems : groupsByQualifiedName.get(qualifiedName),
        {
          id,
          name: table.tableName,
          schema,
          database,
        }
      );
      selectedTables.push({
        id,
        name: table.tableName,
        schema,
        database,
        rowCount: table.rows ?? "—",
        colCount: columns.length || table.columns || 0,
        columns,
        tag: "Source",
      });
    }

    const dependsOnEdited = (source: DerivedSource, visited = new Set<string>()): boolean => {
      if (!editingSource) return false;
      if (source.id === editingSource.id) return true;
      if (visited.has(source.id)) return false;
      visited.add(source.id);
      return (source.parentDerivedSourceIds ?? source.derivedSourceIds ?? []).some((id) => {
        const parent = derivedSources.find((item) => item.id === id);
        return parent ? dependsOnEdited(parent, visited) : id === editingSource.id;
      });
    };
    const derivedTables: TableMeta[] = (derivedSources ?? [])
      .filter((source) => !dependsOnEdited(source))
      .map((source) => ({
        id: source.id,
        name: source.sourceName,
        schema: "CTE",
        database: "CTE",
        rowCount: "—",
        colCount: source.columns.length,
        columns: normalizeColumns(source.columns, {
          id: source.id,
          name: source.sourceName,
          schema: "CTE",
          database: "CTE",
        }),
        tag: "CTE",
      }));

    return [...selectedTables, ...derivedTables];
  }, [derivedSources, editingSource, fullData, sourceAttributeGroups, sources]);

  const derivedSourceMap = useMemo(
    () => new Map((derivedSources ?? []).map((source) => [source.id, source])),
    [derivedSources]
  );

  const isDerivedSourceId = (tableId: string) => derivedSourceMap.has(tableId);

  const getPhysicalSourceTableIds = (tableIds: string[]) => {
    const visited = new Set<string>();
    const resolved = new Set<string>();

    const visit = (tableId: string) => {
      if (visited.has(tableId)) return;
      visited.add(tableId);

      const derivedSource = derivedSourceMap.get(tableId);
      if (!derivedSource) {
        resolved.add(scopedPhysicalTableId(tableId));
        return;
      }

      for (const nestedTableId of derivedSource.tableIds ?? []) {
        visit(nestedTableId);
      }
    };

    for (const tableId of tableIds) {
      visit(tableId);
    }

    return Array.from(resolved);
  };

  const renderSqlSourceReference = (table: TableMeta, alias: string) => {
    if (hydratedReferences[table.id as string]) return hydratedReferences[table.id as string];
    const derivedSource = derivedSourceMap.get(table.id as string);
    if (!derivedSource) {
      return `${table.database}.${table.schema}.${table.name} ${alias}`;
    }

    const sqlText = derivedSource.sqlText?.trim() || `SELECT * FROM ${table.name}`;
    return `(\n${indentSqlBlock(sqlText)}\n) ${alias}`;
  };

  const [sourceName, setSourceName] = useState("");
  const [selectedTableIds, setSelectedTableIds] = useState<string[]>([]);
  const [selectedColumnsByTable, setSelectedColumnsByTable] = useState<Record<string, string[]>>({});
  const [joins, setJoins] = useState<JoinConfig[]>([]);
  const [drivingTable, setDrivingTable] = useState<string | null>(null);
  const [filterGroups, setFilterGroups] = useState<RuleGroup[]>([]);
  const [filterSql, setFilterSql] = useState("");
  const [customSql, setCustomSql] = useState("");
  const [sqlExplicitlyCleared, setSqlExplicitlyCleared] = useState(false);
  const [activeTab, setActiveTab] = useState<"SQL" | "Preview">("SQL");
  const [detectedFunctions, setDetectedFunctions] = useState<DetectedFunction[]>([]);
  const [computedColumns, setComputedColumns] = useState<ComputedColumn[]>([]);
  const [queryClauses, setQueryClauses] = useState<QueryClauseSummary>({ groupBy: [], having: null, orderBy: [] });
  const [hydratedProjection, setHydratedProjection] = useState("");
  const [hydratedAliases, setHydratedAliases] = useState<Record<string, string>>({});
  const [hydratedReferences, setHydratedReferences] = useState<Record<string, string>>({});
  const [activeScope, setActiveScope] = useState<QueryScope | null>(null);
  const scopeBinding = useMemo(() => {
    if (!activeScope) return null;
    try {
      return bindScopeRelations(activeScope, catalogTables);
    } catch {
      // Catalog refresh can temporarily remove metadata for a saved scope.
      // The authored query remains visible during that refresh.
      return null;
    }
  }, [activeScope, catalogTables]);
  const availableTables = scopeBinding?.editorTables ?? catalogTables;
  const [rawFilterMode, setRawFilterMode] = useState(false);
  const [builderBaseline, setBuilderBaseline] = useState<string | null>(null);
  const [columnBaseline, setColumnBaseline] = useState<string | null>(null);
  const [sqlSynchronized, setSqlSynchronized] = useState(false);
  const [isApplying, setIsApplying] = useState(false);
  const validatedSql = useRef<string | null>(null);
  const hydrationSequence = useRef(0);
  const editorGeneration = useRef(0);
  const validationSequence = useRef(0);
  const saveSequence = useRef(0);
  const editorInitialization = useRef<string | null>(null);
  const executableScope = useRef<{ sql: string; scopeId: string; definitionHash: string } | null>(null);
  const [isJoinDefinitionsOpen, setIsJoinDefinitionsOpen] = useState(false);
  const [isJoinModalOpen, setIsJoinModalOpen] = useState(false);
  const [editingJoin, setEditingJoin] = useState<JoinConfig | null>(null);
  const [inspectedTableId, setInspectedTableId] = useState<string | null>(null);
  const [joinFilterPair, setJoinFilterPair] = useState<JoinPairGroup | null>(null);
  const [pendingPairDelete, setPendingPairDelete] = useState<JoinPairGroup | null>(null);
  const [isValidating, setIsValidating] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [nameConflict, setNameConflict] = useState<DerivedSourceNameConflict | null>(null);
  const [previewColumnsState, setPreviewColumnsState] = useState<
    Array<{ name: string; dataType: string; isPrimaryKey?: boolean }>
  >([]);
  const [previewRowsState, setPreviewRowsState] = useState<Array<Record<string, unknown>>>([]);
  const [validationState, setValidationState] = useState<{
    type: "success" | "error";
    message: string;
  } | null>(null);
  const [flowHostHeight, setFlowHostHeight] = useState(DERIVED_MODAL_FLOW_HOST_DEFAULT_HEIGHT);
  const relationshipHeaderRef = useRef<HTMLDivElement>(null);
  const relationshipLegendRef = useRef<HTMLDivElement>(null);
  const allowBuilderChange = useCallback(() => {
    if (isSaving || isApplying || Boolean(customSql && !sqlSynchronized)) {
      setValidationState({ type: "error", message: "Apply the edited SQL before changing visual controls. Your SQL edits have not been discarded." });
      return false;
    }
    if (sqlExplicitlyCleared) setSqlExplicitlyCleared(false);
    return true;
  }, [isSaving, isApplying, customSql, sqlSynchronized, sqlExplicitlyCleared]);

  const resolveMinFlowHostHeight = useCallback(() => {
    const headerHeight = relationshipHeaderRef.current?.offsetHeight ?? 48;
    const legendHeight = relationshipLegendRef.current?.offsetHeight ?? 58;
    return Math.max(
      160,
      DERIVED_MODAL_CANVAS_AREA_MIN_HEIGHT - headerHeight - legendHeight - AIA_RESIZE_HANDLE_THICKNESS,
    );
  }, []);

  const handleCanvasResizeMouseDown = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      event.preventDefault();
      const startY = event.clientY;
      const startHeight = flowHostHeight;
      const minHeight = resolveMinFlowHostHeight();

      const handleMouseMove = (moveEvent: MouseEvent) => {
        const nextHeight = startHeight + (moveEvent.clientY - startY);
        setFlowHostHeight(Math.max(minHeight, nextHeight));
      };

      const handleMouseUp = () => {
        document.removeEventListener("mousemove", handleMouseMove);
        document.removeEventListener("mouseup", handleMouseUp);
        document.body.style.removeProperty("cursor");
        document.body.style.removeProperty("user-select");
      };

      document.body.style.cursor = "row-resize";
      document.body.style.userSelect = "none";
      document.addEventListener("mousemove", handleMouseMove);
      document.addEventListener("mouseup", handleMouseUp);
    },
    [flowHostHeight, resolveMinFlowHostHeight],
  );

  const applySqlHydration = async (
    sqlText: string,
    options?: { preserveManualName?: boolean; fallbackTableIds?: string[]; fallbackDriving?: string | null }
  ) => {
    const sequence = ++hydrationSequence.current;
    setIsApplying(true);
    try {
    const response = await api.post("/v1/derived-sources/parse", { sql: sqlText }, { skipGlobalError: true });
    if (sequence !== hydrationSequence.current) return false;
    const scopes = response.data.query_scopes as QueryScope[];
    const root = scopes.find((scope) => !scope.parent_scope_id);
    const rootRelations = root?.relations ?? [];
    
    const owned = scopes.find((scope) => scope.kind === "cte" && scope.scope_id === rootRelations[0]?.source_scope_id);
    const scope = owned && rootRelations.length === 1 && root?.projection_sql === "*"
      && !root.joins.length && !Object.entries(root.clauses).some(([key, value]) => key !== "with_" && value)
      && rootRelations[0].source_scope_id === owned.scope_id ? owned : root;
    if (!scope || scope.query_kind !== "select") throw new Error("This SQL is preserved in SQL mode; set operations need a scope-aware editor.");
    const definition = String(scope.definition_sql ?? sqlText);
    if (scope.relations.some((relation) => relation.source_scope_id)) {
      // A local CTE is not a physical table. Preserve the complete WITH query;
      // mapping its alias onto a base table would lose filters/ranking/projections.
      const sourceIds = localScopeSourceTables(scope, scopes, catalogTables);
      setSelectedTableIds(sourceIds);
      setDrivingTable(sourceIds[0] ?? null);
      setSelectedColumnsByTable({});
      setJoins([]);
      setActiveScope(null);
      setBuilderBaseline(null);
      setColumnBaseline(null);
      setSqlSynchronized(false);
      setCustomSql(sqlText);
      setSqlExplicitlyCleared(false);
      executableScope.current = null;
      setValidationState({ type: "success", message: "This query uses local CTEs. The full SQL and its physical sources are preserved in SQL mode. Validate SQL to inspect its outputs; visual controls remain locked." });
      return false;
    }
    const binding = bindScopeRelations(scope, catalogTables);
    const hydrated = hydrateBuilderFromSql(definition, catalogTables);
    if (!hydrated) {
      setValidationState({
        type: "error",
        message: "We could not fully map this SQL back into the visual builder. You can still edit the SQL directly.",
      });
      return false;
    }

    const hasUnrepresentedFilter = (groups: RuleGroup[]): boolean => groups.some((group) => group.children.some((child) =>
      child.type === "group" ? hasUnrepresentedFilter([child])
        : !child.field || (child.valueMode === "field" && !child.valueField)));
    const nextTableIds = Array.from(binding.relationIds.values());
    const nextDriving = nextTableIds[0] ?? null;
    const selectedColumns = scopeSelectedColumns(scope, binding, catalogTables);
    const rawWhere = scope.clauses.where?.replace(/^WHERE\s+/i, "") ?? "";
    // The structured parser (sql-hydration.ts) now represents literals, BETWEEN,
    // and bare CASE...END predicates as editable rows, so only fall back to raw
    // SQL mode when it genuinely could not represent part of the WHERE clause.
    const aliasBindings = new Map(scope.relations.map(relation => [
      relation.alias.toLowerCase(), binding.relationIds.get(relation.relation_instance_id)!,
    ]));
    const filters = toRootGroups(rawWhere, aliasBindings, binding.editorTables);
    const useRawFilter = Boolean(rawWhere) && (aliasBindings.size !== scope.relations.length
      || !filters.length || hasUnrepresentedFilter(filters));
    const nextFilters = useRawFilter ? [] : filters;

    setSelectedTableIds(nextTableIds);
    setDrivingTable(nextDriving);
    setSelectedColumnsByTable(selectedColumns);
    setJoins(binding.joins);
    setFilterGroups(nextFilters);
    setFilterSql(rawWhere);
    setRawFilterMode(useRawFilter);
    setActiveScope(scope);
    setDetectedFunctions(hydrated.detectedFunctions);
    setComputedColumns(hydrated.computedColumns);
    const clause = (key: string, prefix: RegExp) => scope.clauses[key]?.replace(prefix, "") ?? null;
    setQueryClauses({
      groupBy: scope.clauses.group ? [clause("group", /^GROUP BY\s+/i)!] : [],
      having: clause("having", /^HAVING\s+/i), qualify: clause("qualify", /^QUALIFY\s+/i),
      orderBy: scope.clauses.order ? [clause("order", /^ORDER BY\s+/i)!] : [],
      limit: clause("limit", /^LIMIT\s+/i), offset: clause("offset", /^OFFSET\s+/i),
    });
    setHydratedProjection(scope.projection_sql);
    setHydratedAliases(binding.aliases);
    setHydratedReferences(binding.references);
    setColumnBaseline(JSON.stringify(selectedColumns));
    setBuilderBaseline(JSON.stringify([nextTableIds, nextDriving, selectedColumns, binding.joins, nextFilters, rawWhere]));
    setSqlSynchronized(true);
    // Retain authored comments and formatting when the full query is the
    // editable scope. Scope metadata is still parsed for the visual controls.
    setCustomSql(scope === root ? sqlText : definition);
    setSqlExplicitlyCleared(false);
    executableScope.current = scope === root ? null : { sql: sqlText, scopeId: scope.scope_id, definitionHash: scope.definition_hash };

    if (!options?.preserveManualName) {
      const suggestedName = suggestBusinessName(
        draftSource?.requestSummary ?? sourceName,
        binding.editorTables.filter((table) => nextTableIds.includes(table.id as string)),
      );
      setSourceName((prev) => {
        if (duplicateMode) return prev;
        if (editingSource?.sourceName && !duplicateMode) return editingSource.sourceName;
        if (draftSource?.sourceNameSuggestion && draftSource.sourceNameSuggestion.trim()) {
          return suggestBusinessName(
            draftSource.requestSummary ?? draftSource.sourceNameSuggestion,
            binding.editorTables.filter((table) => nextTableIds.includes(table.id as string)),
          );
        }
        return prev.trim() ? prev : suggestedName;
      });
    }
    return true;
    } catch (error) {
      if (sequence !== hydrationSequence.current) return false;
      const message = getApiErrorMessage(error, "Unable to apply SQL to the builder.");
      if (message.startsWith("Unavailable source identity:")) {
        // The SQL reads a table that is not a selected source of this mapping.
        // Keep the authored query; saving records every table the SQL reads.
        setActiveScope(null);
        setBuilderBaseline(null);
        setColumnBaseline(null);
        setSqlSynchronized(false);
        setCustomSql(sqlText);
        setSqlExplicitlyCleared(false);
        executableScope.current = null;
        setValidationState({ type: "success", message: "This query reads tables that are not selected sources in this mapping. The full SQL is preserved in SQL mode and saving records all of its tables. Validate SQL to inspect its outputs; visual controls remain locked." });
        return false;
      }
      setValidationState({ type: "error", message });
      return false;
    } finally {
      if (sequence === hydrationSequence.current) setIsApplying(false);
    }
  };

  useEffect(() => {
    if (!isOpen) {
      editorInitialization.current = null;
      hydrationSequence.current += 1;
      editorGeneration.current += 1;
      validationSequence.current += 1;
      saveSequence.current += 1;
      return;
    }
    const editorKey = editingSource?.id ?? draftSource?.generatedByRequestId ?? "new";
    if (editorInitialization.current === editorKey || !catalogTables.length) return;
    editorInitialization.current = editorKey;
    editorGeneration.current += 1;
    validationSequence.current += 1;
    saveSequence.current += 1;
    setIsSaving(false);
    setIsValidating(false);
    setBuilderBaseline(null);
    setColumnBaseline(null);
    setHydratedProjection("");
    setHydratedAliases({});
    setHydratedReferences({});
    setActiveScope(null);
    setRawFilterMode(false);
    validatedSql.current = null;
    setSqlSynchronized(false);
    executableScope.current = null;

    const fallbackDriving =
      (drivingTableId && catalogTables.find((table) => table.id === scopedPhysicalTableId(drivingTableId))?.id) ||
      catalogTables[0]?.id ||
      null;
    const initialTableIds = editingSource?.tableIds?.length
      ? editingSource.tableIds
      : draftSource?.selectedTableIds?.length
        ? draftSource.selectedTableIds
        : fallbackDriving
          ? [fallbackDriving]
          : [];

    const initialSelectedColumns =
      editingSource?.selectedColumnsByTable && Object.keys(editingSource.selectedColumnsByTable).length
        ? editingSource.selectedColumnsByTable
        : editingSource?.columns?.length
        ? editingSource.columns.reduce<Record<string, string[]>>((acc, column) => {
            const tableId = column.tableId;
            const columnName = column.name;
            if (!tableId || !columnName) return acc;
            acc[tableId] = [...(acc[tableId] ?? []), columnName];
            return acc;
          }, {})
        : draftSource?.selectedColumnsByTable && Object.keys(draftSource.selectedColumnsByTable).length
          ? draftSource.selectedColumnsByTable
          : Object.fromEntries(initialTableIds.map((tableId) => [tableId, []]));

    setSourceName(
      (duplicateMode && editingSource ? `${editingSource.sourceName}_copy` : editingSource?.sourceName) ??
        draftSource?.sourceNameSuggestion ??
        suggestBusinessName(draftSource?.requestSummary, catalogTables.filter((table) =>
          initialTableIds.some(id => scopedPhysicalTableId(id) === table.id)))
    );
    setSelectedTableIds(initialTableIds);
    setSelectedColumnsByTable(initialSelectedColumns);
    setJoins(editingSource?.joins ?? []);
    setDrivingTable(editingSource?.drivingTableId ?? draftSource?.drivingTableId ?? fallbackDriving);
    setFilterGroups(editingSource?.filters ?? []);
    setFilterSql("");
    setCustomSql(editingSource?.sqlText ?? draftSource?.sqlText ?? "");
    setSqlExplicitlyCleared(false);
    setDetectedFunctions([]);
    setComputedColumns([]);
    setQueryClauses({ groupBy: [], having: null, orderBy: [] });
    setActiveTab("SQL");
    setEditingJoin(null);
    setIsJoinDefinitionsOpen(false);
    setIsJoinModalOpen(false);
    setInspectedTableId(null);
    setJoinFilterPair(null);
    setPendingPairDelete(null);
    setPreviewColumnsState(
      editingSource?.previewColumns?.map((column) => ({
        name: column.name,
        dataType: column.dataType,
        isPrimaryKey: column.isPrimaryKey,
      })) ?? []
    );
    setPreviewRowsState(editingSource?.previewRows ?? []);
    setValidationState(null);

    const sqlSeed = editingSource?.sqlText ?? draftSource?.sqlText ?? "";
    if (sqlSeed.trim()) {
      queueMicrotask(() => {
        void applySqlHydration(sqlSeed, {
          fallbackTableIds: initialTableIds,
          fallbackDriving: editingSource?.drivingTableId ?? draftSource?.drivingTableId ?? fallbackDriving,
        });
      });
    }
  }, [catalogTables, drivingTableId, draftSource, editingSource, isOpen]);

  const selectedTables = useMemo(() => {
    return availableTables.filter((table) => selectedTableIds.includes(table.id as string));
  }, [availableTables, selectedTableIds]);

  const cachedRelationships = useMemo(() => {
    const selectedIdSet = new Set(selectedTableIds);
    return relationships.filter(
      (join) =>
        !!join.leftTableId &&
        !!join.rightTableId &&
        selectedIdSet.has(join.leftTableId) &&
        selectedIdSet.has(join.rightTableId)
    );
  }, [relationships, selectedTableIds]);

  useEffect(() => {
    let cancelled = false;

    const loadRelationships = async () => {
      if (editingSource?.sqlText || draftSource?.sqlText || customSql || !isOpen) return;
      const physicalSelectedTableIds = selectedTableIds.filter(
        (tableId) => !isDerivedSourceId(tableId)
      );

      if (physicalSelectedTableIds.length < 2) {
        // Keep user-defined joins (including CTE↔table joins). Only drop auto/locked FK suggestions.
        setJoins((prev) => prev.filter((join) => !join.locked));
        return;
      }

      if (cachedRelationships.length > 0) {
        setJoins((prev) => {
          const manual = prev.filter((join) => !join.locked);
          const auto = cachedRelationships.map((join) =>
            orientJoinAroundDrivingTable(
              {
                ...join,
                locked: join.locked ?? true,
                source: join.source ?? "FOREIGN_KEY",
              },
              drivingTable
            )
          );
          const manualSignatures = new Set(manual.map(joinSignature));
          return [...manual, ...auto.filter((join) => !manualSignatures.has(joinSignature(join)))];
        });
        return;
      }

      try {
        const relationships = await dbService.getTableRelationships(
          physicalSelectedTableIds.map((tableId) => toTableRef(tableId))
        );
        if (cancelled) return;

        const autoJoins: JoinConfig[] = relationships
          .filter((item) => !item.review_required)
          .map(
          (item: {
            id?: string;
            left_table: { database: string; schema: string; table: string };
            right_table: { database: string; schema: string; table: string };
            constraint_name?: string | null;
            join_type?: "INNER" | "LEFT" | "RIGHT" | "FULL";
            source?: "FOREIGN_KEY" | "USER_DEFINED" | "SEMANTIC_VIEW" | "LEARNED" | null;
            locked?: boolean;
            review_required?: boolean;
            conditions?: Array<{
              left_column?: string;
              right_column?: string;
              fk_column?: string;
              pk_column?: string;
              operator?: string;
            }>;
          }) => ({
            id:
              item.id ??
              item.constraint_name ??
              `${item.left_table.database}.${item.left_table.schema}.${item.left_table.table}__${item.right_table.database}.${item.right_table.schema}.${item.right_table.table}`,
            leftTableId: `${item.left_table.database}.${item.left_table.schema}.${item.left_table.table}`,
            rightTableId: `${item.right_table.database}.${item.right_table.schema}.${item.right_table.table}`,
            constraintName: item.constraint_name ?? undefined,
            joinType: item.join_type ?? "INNER",
            source: item.source ?? "FOREIGN_KEY",
            locked: item.locked ?? true,
            conditions: (item.conditions ?? [])
              .filter(
                (condition) =>
                  (condition.left_column || condition.fk_column) &&
                  (condition.right_column || condition.pk_column)
              )
              .map((condition) => ({
                leftColumn: (condition.left_column ?? condition.fk_column) as string,
                rightColumn: (condition.right_column ?? condition.pk_column) as string,
                operator: condition.operator ?? "=",
                ...joinConnectorPayload((condition as { connector?: unknown }).connector),
              })),
          })
        ).map((join: JoinConfig) => orientJoinAroundDrivingTable(join, drivingTable));

        setJoins((prev) => {
          const manual = prev.filter((join) => !join.locked);
          const manualSignatures = new Set(manual.map(joinSignature));
          return [...manual, ...autoJoins.filter((join) => !manualSignatures.has(joinSignature(join)))];
        });
      } catch {
        if (!cancelled) {
          setValidationState({
            type: "error",
            message: "Unable to load automatic table relationships right now.",
          });
        }
      }
    };

    void loadRelationships();

    return () => {
      cancelled = true;
    };
  }, [cachedRelationships, drivingTable, selectedTableIds, derivedSourceMap, editingSource, draftSource, customSql, isOpen]);

  const tableAliasById = useMemo(() => {
    return Object.fromEntries(
      selectedTables.map((table, index) => [table.id as string, hydratedAliases[table.id as string] ?? buildAlias(table, index)])
    ) as Record<string, string>;
  }, [selectedTables, hydratedAliases]);

  // Offer every table the CTE can read (not only the selected ones) so typing a
  // new FROM/JOIN target also completes; aliases come from the selected tables.
  const sqlCompletionCandidates = useMemo(() => {
    const identifiers = availableTables.flatMap((table) => {
      const tableName = String(table.name ?? "").trim();
      const qualifiedTable = table.database === "CTE"
        ? tableName
        : [table.database, table.schema, tableName].filter(Boolean).join(".");
      const alias = tableAliasById[table.id as string] ?? "";
      const columns = (table.columns ?? []).flatMap((column) => {
        const name = String(column.name ?? "").trim();
        if (!name) return [];
        return [name, tableName ? `${tableName}.${name}` : "", alias ? `${alias}.${name}` : ""].filter(Boolean);
      });
      return [alias, tableName, qualifiedTable, ...columns].filter(Boolean);
    });
    return mergeSqlCompletionCandidates(identifiers, SQL_FUNCTION_COMPLETIONS, SQL_COMPLETION_KEYWORDS);
  }, [availableTables, tableAliasById]);

  const layoutPositions = useMemo(
    () =>
      buildRelationshipLayout(
        selectedTables.map((table) => table.id as string),
        drivingTable,
        joins,
        RELATIONSHIP_LAYOUT_FULL,
      ),
    [drivingTable, joins, selectedTables],
  );

  // Derived rather than stored: if the inspected table is deselected, inspect
  // mode falls away on its own instead of leaving every card dimmed.
  const activeInspectedId = selectedTables.some((table) => table.id === inspectedTableId)
    ? inspectedTableId
    : null;

  const inspectorJoinChips = useMemo(() => {
    if (!activeInspectedId) return [];
    const nameById = new Map(selectedTables.map((table) => [table.id as string, table.name ?? "—"]));
    // Collapse a table pair's joins into one chip per counterpart + join type.
    const grouped = new Map<string, { id: string; label: string; count: number }>();
    for (const join of joins) {
      const isLeft = join.leftTableId === activeInspectedId;
      const isRight = join.rightTableId === activeInspectedId;
      if (!isLeft && !isRight) continue;
      const otherId = isLeft ? join.rightTableId : join.leftTableId;
      const joinType = join.joinType ?? "INNER";
      const key = `${joinType}:${otherId ?? ""}`;
      const existing = grouped.get(key);
      if (existing) {
        existing.count += 1;
        continue;
      }
      grouped.set(key, {
        id: key,
        label: `${joinType} → ${nameById.get(otherId as string) ?? otherId ?? "—"}`,
        count: 1,
      });
    }
    return [...grouped.values()];
  }, [activeInspectedId, joins, selectedTables]);

  const inspectorJoinConditionColumns = useMemo(() => {
    if (!activeInspectedId) return [];
    const columns = new Set<string>();
    for (const join of joins) {
      const isLeft = join.leftTableId === activeInspectedId;
      const isRight = join.rightTableId === activeInspectedId;
      if (!isLeft && !isRight) continue;
      for (const condition of join.conditions ?? []) {
        const column = isLeft ? condition.leftColumn : condition.rightColumn;
        if (column) columns.add(column);
      }
    }
    return [...columns];
  }, [activeInspectedId, joins]);

  const relationshipNodes = useMemo(() => {
    return selectedTables.map((table, tableIndex) => {
      const isDriving = table.id === drivingTable;
      const isDerived = isDerivedTableMeta(table) || table.schema === "DERIVED";
      const chip = tagChipPalette(table.tag ?? "Source");
      const cardTheme = getTableCardTheme(
        isDriving ? "target" : isDerived ? "derived" : "source",
        LINEAGE_SOURCE_ACCENTS[tableIndex % LINEAGE_SOURCE_ACCENTS.length],
      );
      return {
        id: table.id as string,
        type: "tableNode",
        position: layoutPositions[table.id as string] ?? { x: 48, y: 48 },
        data: {
          label: table.name ?? "—",
          schema: table.schema ?? "—",
          database: table.database ?? "—",
          tag: isDriving ? "Driving" : table.tag ?? "Source",
          tagBg: table.tagBg ?? chip.tagBg,
          tagFg: table.tagFg ?? chip.tagFg,
          secondaryTag: isDerived ? "CTE" : undefined,
          secondaryTagBg: "#dcfce7",
          secondaryTagFg: "#166534",
          rowCount: table.rowCount ?? "—",
          colCount: table.colCount ?? table.columns?.length ?? 0,
          columns: table.columns ?? [],
          selectableColumns: true,
          selectedColumns: selectedColumnsByTable[table.id as string] ?? [],
          showColumnSearch: true,
          onToggleColumn: (columnName: string, checked: boolean) => {
            if (!allowBuilderChange()) return;
            setSelectedColumnsByTable((prev) => {
              const current = new Set(prev[table.id as string] ?? []);
              if (checked) current.add(columnName);
              else current.delete(columnName);
              return { ...prev, [table.id as string]: Array.from(current) };
            });
          },
          variant: "lineage" as const,
          metaLabel: `${table.schema ?? "—"} · ${table.database ?? "—"}`,
          hideBadge: true,
          showTagChip: true,
          accentColor: cardTheme.accentColor,
          surfaceTint: "#ffffff",
          headerBg: cardTheme.headerBg,
          iconBg: cardTheme.iconBg,
          iconColor: cardTheme.iconColor,
          badgeBg: cardTheme.badgeBg,
          badgeFg: cardTheme.badgeFg,
          pillBg: cardTheme.pillBg,
          pillBorder: cardTheme.pillBorder,
          pillFg: cardTheme.pillFg,
          // Clicking the open card again collapses it back to the summary pill.
          onInspect: () =>
            setInspectedTableId((previous) =>
              previous === (table.id as string) ? null : (table.id as string),
            ),
          inspected: activeInspectedId === table.id,
          dimmed: activeInspectedId !== null && activeInspectedId !== table.id,
          // The column browser (with search and checkboxes) opens inside the card.
          inlineInspector: true,
          joinChips: activeInspectedId === table.id ? inspectorJoinChips : undefined,
          joinConditionColumns:
            activeInspectedId === table.id ? inspectorJoinConditionColumns : undefined,
        } satisfies TableNodeData,
      };
    });
  }, [
    activeInspectedId,
    allowBuilderChange,
    drivingTable,
    inspectorJoinChips,
    inspectorJoinConditionColumns,
    layoutPositions,
    selectedColumnsByTable,
    selectedTables,
  ]);

  const [nodes, setNodes, onNodesChange] = useNodesState(relationshipNodes);

  useEffect(() => {
    setNodes((previousNodes) =>
      mergeRelationshipNodePositions(
        relationshipNodes,
        previousNodes,
        layoutPositions,
        RELATIONSHIP_LAYOUT_FULL,
        {
          joins,
          drivingTableId: drivingTable,
        },
      ),
    );
  }, [drivingTable, joins, layoutPositions, relationshipNodes, setNodes]);


  const joinPairGroups = useMemo(() => {
    const groups = new Map<string, JoinPairGroup>();
    for (const join of joins) {
      const first = join.conditions?.[0];
      if (!join.id || !join.leftTableId || !join.rightTableId) continue;
      if ((!first?.leftColumn || !first?.rightColumn) && !join.sqlPredicate) continue;
      const key = [join.leftTableId, join.rightTableId].sort().join("|");
      const existing = groups.get(key);
      if (existing) {
        existing.joins.push(join);
        continue;
      }
      groups.set(key, { key, leftTableId: join.leftTableId, rightTableId: join.rightTableId, joins: [join] });
    }
    return [...groups.values()];
  }, [joins]);

  const joinPairLabel = useCallback(
    (group: JoinPairGroup) => {
      const nameOf = (tableId: string) =>
        selectedTables.find((table) => table.id === tableId)?.name ?? tableId;
      return `${nameOf(group.leftTableId)} ↔ ${nameOf(group.rightTableId)}`;
    },
    [selectedTables],
  );

  const relationshipEdges = useMemo(() => {
    const nodeXById = new Map(nodes.map((node) => [node.id, node.position.x]));
    return joinPairGroups
      .map((group) => {
        const leftTable = selectedTables.find((table) => table.id === group.leftTableId);
        const rightTable = selectedTables.find((table) => table.id === group.rightTableId);
        // Attach on the near side so a right-to-left join does not loop around.
        const forward =
          (nodeXById.get(group.rightTableId) ?? 0) >= (nodeXById.get(group.leftTableId) ?? 0);
        const sourceHandle = resolveTableHeaderHandleId(leftTable, "source", forward ? "right" : "left");
        const targetHandle = resolveTableHeaderHandleId(rightTable, "target", forward ? "left" : "right");
        if (!sourceHandle || !targetHandle) return null;

        const joinTypes = new Set(group.joins.map((join) => join.joinType ?? "INNER"));
        const joinType = joinTypes.size === 1 ? [...joinTypes][0] : "MIXED";
        const joinCount = group.joins.length;
        const leftName = leftTable?.name ?? group.leftTableId;
        const rightName = rightTable?.name ?? group.rightTableId;
        return {
          id: `pair:${group.key}`,
          source: group.leftTableId,
          target: group.rightTableId,
          sourceHandle,
          targetHandle,
          type: "tableEdge",
          data: {
            joinType,
            joinCount,
            conditionCount: group.joins.reduce(
              (total, join) => total + (join.sqlPredicate && !join.conditions?.length ? 1 : (join.conditions?.length ?? 0)),
              0,
            ),
            muted:
              activeInspectedId !== null &&
              activeInspectedId !== group.leftTableId &&
              activeInspectedId !== group.rightTableId,
            label: `${leftName} → ${rightName} · ${joinCount} ${joinType} join${joinCount === 1 ? "" : "s"}`,
            onDelete: () => setPendingPairDelete(group),
            onEdit: () => {
              if (joinCount === 1) {
                setEditingJoin(group.joins[0]);
                setIsJoinModalOpen(true);
                return;
              }
              setJoinFilterPair(group);
              setIsJoinDefinitionsOpen(true);
            },
          },
          markerEnd: { type: MarkerType.ArrowClosed, color: "#cbd5e1" },
        } satisfies Edge;
      })
      .filter(Boolean) as Edge[];
  }, [activeInspectedId, joinPairGroups, nodes, selectedTables]);

  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);

  useEffect(() => {
    setEdges(relationshipEdges);
  }, [relationshipEdges, setEdges]);

  useEffect(() => {
    const ids = new Set(selectedTableIds);
    setJoins((prev) =>
      prev.filter(
        (join) =>
          !!join.leftTableId &&
          !!join.rightTableId &&
          ids.has(join.leftTableId) &&
          ids.has(join.rightTableId)
      )
    );
  }, [selectedTableIds]);

  const onConnect = (params: Connection) => {
    if (!allowBuilderChange()) return;
    const leftTableId = params.source;
    const rightTableId = params.target;
    const leftColumn = parseRelationshipHandleId(params.sourceHandle, "source");
    const rightColumn = parseRelationshipHandleId(params.targetHandle, "target");
    const fromHeader =
      isTableHeaderHandle(params.sourceHandle) || isTableHeaderHandle(params.targetHandle);

    if (!leftTableId || !rightTableId) return;
    if (!fromHeader && (!leftColumn || !rightColumn)) return;

    const existing = joins.find(
      (join) => join.leftTableId === leftTableId && join.rightTableId === rightTableId
    );
    setEditingJoin(
      existing ?? {
        id: `${leftTableId}__${rightTableId}`,
        leftTableId,
        rightTableId,
        joinType: "LEFT",
        conditions:
          leftColumn && rightColumn
            ? [{ leftColumn, operator: "=", rightColumn }]
            : [{ leftColumn: "", operator: "=", rightColumn: "" }],
      }
    );
    setIsJoinModalOpen(true);
  };

  const toggleTableSelection = (tableId: string) => {
    if (!allowBuilderChange()) return;
    if (activeScope && selectedTableIds.includes(tableId)) {
      setValidationState({ type: "error", message: "Remove an imported relation in SQL and apply it so dependent outputs and predicates can be checked together." });
      return;
    }
    setSelectedTableIds((prev) => {
      if (prev.includes(tableId)) {
        const next = prev.filter((id) => id !== tableId);
        if (drivingTable === tableId) {
          setDrivingTable(next[0] ?? null);
        }
        setSelectedColumnsByTable((current) => {
          const nextMap = { ...current };
          delete nextMap[tableId];
          return nextMap;
        });
        return next;
      }

      setSelectedColumnsByTable((current) => ({
        ...current,
        [tableId]: current[tableId] ?? [],
      }));
      if (!drivingTable) {
        setDrivingTable(tableId);
      }
      return [...prev, tableId];
    });
  };

  const selectedColumnEntries = useMemo(() => {
    return selectedTables.flatMap((table) =>
      (selectedColumnsByTable[table.id as string] ?? [])
        .map((columnName) => {
          const column = (table.columns ?? []).find((item) => item.name === columnName);
          if (!column) return null;
          return {
            table,
            column: {
              ...column,
              tableId: table.id as string,
              tableName: table.name,
            },
          };
        })
        .filter(Boolean) as Array<{ table: TableMeta; column: Column }>
    );
  }, [selectedColumnsByTable, selectedTables]);

  const previewColumns = useMemo(() => {
    return [
      { key: "index", label: "#", align: "left" as const },
      ...previewColumnsState.map((column) => ({
        key: column.name,
        label: (
          <AiaBox sx={{ display: "flex", flexDirection: "column", gap: 0.25 }}>
            <AiaText sx={{ fontSize: 12, fontWeight: 800, color: "#0f172a" }}>
              {column.name}
            </AiaText>
            <AiaBox sx={{ display: "flex", alignItems: "center", gap: 0.5, flexWrap: "wrap" }}>
              {column.isPrimaryKey ? (
                <AiaBox
                  sx={{
                    px: 0.75,
                    py: 0.15,
                    borderRadius: 1,
                    backgroundColor: "#fef3c7",
                    color: "#92400e",
                    fontSize: 10,
                    fontWeight: 700,
                  }}
                >
                  PK
                </AiaBox>
              ) : null}
              <AiaBox
                sx={{
                  px: 0.75,
                  py: 0.15,
                  borderRadius: 1,
                  backgroundColor: "#f1f5f9",
                  color: "#64748b",
                  fontSize: 10,
                  fontWeight: 700,
                }}
              >
                {column.dataType}
              </AiaBox>
            </AiaBox>
          </AiaBox>
        ),
      })),
    ];
  }, [previewColumnsState]);

  const previewRows = useMemo(() => {
    return previewRowsState.map((values, index) => ({
      index: index + 1,
      ...values,
    }));
  }, [previewRowsState]);

  const projectionResult = useMemo(() => {
    if (!activeScope || !columnBaseline) return { sql: hydratedProjection, error: null };
    try {
      return { sql: scopeProjection(activeScope, bindScopeRelations(activeScope, catalogTables), catalogTables,
        selectedColumnsByTable, JSON.parse(columnBaseline), tableAliasById), error: null };
    } catch (error) {
      return { sql: hydratedProjection, error: getApiErrorMessage(error, "The output projection cannot be edited safely.") };
    }
  }, [activeScope, catalogTables, columnBaseline, hydratedProjection, selectedColumnsByTable, tableAliasById]);
  const incompleteColumnCatalog = activeScope
    ? scopeHasIncompleteColumnCatalog(activeScope, selectedTableIds, availableTables) : false;

  const generatedSqlExpression = useMemo(() => {
    const drivingSource =
      selectedTables.find((table) => table.id === drivingTable) ?? selectedTables[0] ?? null;
    const lines = [
      ...(activeScope?.clauses.with_ ? [activeScope.clauses.with_] : []),
      activeScope?.clauses.distinct ? `SELECT ${activeScope.clauses.distinct}` : "SELECT",
    ];

    if (activeScope && projectionResult.sql) {
      lines.push(`  ${projectionResult.sql}`);
    } else if (selectedColumnEntries.length > 0) {
      lines.push(
        selectedColumnEntries
          .map(({ table, column }) => {
            const alias = tableAliasById[table.id as string] ?? "t";
            return `  ${alias}.${column.name}`;
          })
          .join(",\n")
      );
    } else {
      lines.push("  -- Select columns from the table cards above");
    }

    if (drivingSource) {
      lines.push(
        `FROM ${renderSqlSourceReference(
          drivingSource,
          tableAliasById[drivingSource.id as string]
        )}`
      );
    } else {
      lines.push("FROM [Select one or more source tables]");
    }

    for (const join of joins) {
      const leftTable = selectedTables.find((table) => table.id === join.leftTableId);
      const rightTable = selectedTables.find((table) => table.id === join.rightTableId);
      if (!leftTable || !rightTable || (!join.conditions?.length && !join.sqlPredicate)) continue;

      const rightAlias = tableAliasById[rightTable.id as string];
      const conditions = (join.conditions ?? [])
        .filter((condition) => condition.leftColumn && condition.rightColumn)
        .map((condition) => {
          const leftAlias = tableAliasById[leftTable.id as string];
          return {
            sql: `${leftAlias}.${condition.leftColumn} ${condition.operator ?? "="} ${rightAlias}.${condition.rightColumn}`,
            connector: condition.connector,
          };
        });

      if (!conditions.length && !join.sqlPredicate) continue;

      lines.push(
        `${join.joinType ?? "INNER"} JOIN ${renderSqlSourceReference(rightTable, rightAlias)}`
      );
      lines.push(`  ON ${join.sqlPredicate || joinOnPredicate(conditions, "\n  ")}`);
    }

    if (filterSql.trim()) {
      lines.push("WHERE");
      lines.push(`  ${filterSql.split("\n").join("\n  ")}`);
    }

    if (queryClauses.groupBy.length > 0) {
      lines.push("GROUP BY");
      lines.push(`  ${queryClauses.groupBy.join(",\n  ")}`);
    }

    if (queryClauses.having?.trim()) {
      lines.push("HAVING");
      lines.push(`  ${queryClauses.having}`);
    }
    if (activeScope?.clauses.windows) lines.push(activeScope.clauses.windows);

    if (queryClauses.orderBy.length > 0) {
      lines.push("ORDER BY");
      lines.push(`  ${queryClauses.orderBy.join(",\n  ")}`);
    }
    if (queryClauses.qualify) {
      const orderIndex = lines.indexOf("ORDER BY");
      lines.splice(orderIndex < 0 ? lines.length : orderIndex, 0, `QUALIFY ${queryClauses.qualify}`);
    }
    if (queryClauses.limit) lines.push(`LIMIT ${queryClauses.limit}`);
    if (queryClauses.offset) lines.push(`OFFSET ${queryClauses.offset}`);

    return lines.join("\n");
  }, [
    derivedSourceMap,
    drivingTable,
    filterGroups.length,
    filterSql,
    joins,
    queryClauses.groupBy,
    queryClauses.having,
    queryClauses.orderBy,
    selectedColumnEntries,
    selectedTables,
    tableAliasById,
    hydratedProjection,
    columnBaseline,
    selectedColumnsByTable,
    queryClauses.qualify,
    queryClauses.limit,
    queryClauses.offset,
    activeScope,
    projectionResult.sql,
    hydratedReferences,
  ]);

  const builderChanged = builderBaseline !== null
    && builderBaseline !== JSON.stringify([selectedTableIds, drivingTable, selectedColumnsByTable, joins, filterGroups, filterSql]);
  const effectiveSqlExpression = sqlExplicitlyCleared ? ""
    : sqlSynchronized && builderChanged ? generatedSqlExpression : customSql || generatedSqlExpression;
  const currentEditorState = useRef({ isOpen, sql: effectiveSqlExpression, identity: editingSource?.id ?? draftSource?.generatedByRequestId ?? "new" });
  currentEditorState.current = { isOpen, sql: effectiveSqlExpression, identity: editingSource?.id ?? draftSource?.generatedByRequestId ?? "new" };
  useEffect(() => {
    if (!isOpen) return;
    setPreviewColumnsState((prev) => (prev.length ? [] : prev));
    setPreviewRowsState((prev) => (prev.length ? [] : prev));
    if (!validatedSql.current || validatedSql.current === effectiveSqlExpression) return;
    validatedSql.current = null;
    setValidationState((prev) => prev?.type === "success"
      ? { type: "success", message: "SQL changed. Re-run validation to refresh the preview." } : prev);
  }, [effectiveSqlExpression, isOpen]);
  const executableSql = async () => {
    if (sqlSynchronized && projectionResult.error) throw new Error(projectionResult.error);
    const wrapper = executableScope.current;
    if (!wrapper) return effectiveSqlExpression;
    const response = await api.post("/v1/derived-sources/render", {
      sql: wrapper.sql, scope_id: wrapper.scopeId, definition_sql: effectiveSqlExpression,
      expected_definition_hash: wrapper.definitionHash,
    });
    return String(response.data.sql_text);
  };

  const persistedSourceTables = useMemo(
    () =>
      getPhysicalSourceTableIds(selectedTableIds).map((tableId) => toTableRef(tableId)),
    [selectedTableIds, derivedSourceMap]
  );

  const buildDerivedPayload = () => ({
    derived_source_id: !duplicateMode && editingSource?.sourceName.trim() === sourceName.trim()
      ? editingSource.id : null,
    derived_source_name: sourceName.trim(),
    sql_text: effectiveSqlExpression,
    definition_sql: effectiveSqlExpression,
    query_scope: {},
    source_tables: persistedSourceTables,
    parent_derived_source_ids: selectedTableIds.filter((tableId) => derivedSourceMap.has(tableId)),
    driving_table:
      drivingTable && !isDerivedSourceId(drivingTable) ? toTableRef(drivingTable) : null,
    relationships: joins.filter((join) => !isDerivedSourceId(join.leftTableId ?? "") && !isDerivedSourceId(join.rightTableId ?? ""))
      .map(toRelationshipPayload),
    filters: filterGroups,
    selected_columns_by_table: selectedColumnsByTable,
    // No fabricated text: when nothing was supplied the backend writes a
    // structural description from the tables, joins and outputs.
    purpose:
      draftSource?.purpose ??
      draftSource?.requestSummary ??
      editingSource?.purpose ??
      null,
    business_description:
      draftSource?.businessDescription ??
      draftSource?.requestSummary ??
      editingSource?.businessDescription ??
      null,
    grain: draftSource?.grain ?? editingSource?.grain ?? null,
    keys: draftSource?.keys ?? editingSource?.keys ?? [],
    output_columns:
      draftSource?.outputColumns?.length
        ? draftSource.outputColumns
        : previewColumnsState.map((column) => ({
            name: column.name,
            data_type: column.dataType,
            is_primary_key: column.isPrimaryKey ?? false,
          })),
    column_semantics: draftSource?.columnSemantics ?? editingSource?.columnSemantics ?? [],
    generated_by_request_id: draftSource?.generatedByRequestId ?? null,
    project_id: activeProjectId ?? null,
    sttm_id: activeSttmId ?? null,
  });

  const handleValidateSql = async () => {
    if (!sourceName.trim()) {
      setValidationState({ type: "error", message: "Enter a derived table name before validating." });
      return;
    }
    if (!selectedTableIds.length) {
      setValidationState({ type: "error", message: "Select at least one source table to validate the SQL." });
      return;
    }
    if (!customSql.trim() && !selectedColumnEntries.length) {
      setValidationState({ type: "error", message: "Select one or more columns to include in the derived table." });
      return;
    }
    const validationRequest = currentEditorState.current;
    const generation = editorGeneration.current;
    const attempt = ++validationSequence.current;
    const isCurrentValidation = () => currentEditorState.current.isOpen
      && generation === editorGeneration.current && attempt === validationSequence.current
      && currentEditorState.current.identity === validationRequest.identity
      && currentEditorState.current.sql === validationRequest.sql;
    try {
      setIsValidating(true);
      const sql = await executableSql();
      if (!isCurrentValidation()) return;
      const result = await dbService.validateDerivedSource({ ...buildDerivedPayload(), sql_text: sql });
      if (!isCurrentValidation()) return;
      validatedSql.current = effectiveSqlExpression;
      if (!executableScope.current && result.sql_text?.trim() && result.sql_text.trim() !== effectiveSqlExpression.trim()) {
        setCustomSql(result.sql_text);
        setSqlExplicitlyCleared(false);
      }
      setPreviewColumnsState(
        (result.preview_columns ?? []).map((column: { name: string; data_type: string; is_primary_key?: boolean }) => ({
          name: column.name,
          dataType: column.data_type,
          isPrimaryKey: column.is_primary_key ?? false,
        }))
      );
      setPreviewRowsState(
        (result.preview_rows ?? []).map((row: { values: Record<string, unknown> }) => row.values)
      );
      setValidationState({ type: "success", message: result.message ?? "SQL validated successfully." });
      setActiveTab("Preview");
    } catch (error) {
      if (!isCurrentValidation()) return;
      setValidationState({
        type: "error",
        message: getApiErrorMessage(error, "Unable to validate the SQL in Snowflake right now."),
      });
    } finally {
      if (generation === editorGeneration.current && attempt === validationSequence.current) setIsValidating(false);
    }
  };

  const handleApplySqlToBuilder = async () => {
    if (!effectiveSqlExpression.trim()) {
      setValidationState({ type: "error", message: "Paste, upload, or generate SQL first." });
      return;
    }
    const sequence = ++hydrationSequence.current;
    setIsApplying(true);
    try {
      const sql = await executableSql();
      if (sequence !== hydrationSequence.current) return;
      const applied = await applySqlHydration(sql, { preserveManualName: false });
      if (applied) setValidationState({
        type: "success",
        message: "SQL applied to the relationship canvas, selected columns, and filter builder.",
      });
    } catch (error) {
      if (sequence === hydrationSequence.current) {
        setIsApplying(false);
        setValidationState({ type: "error", message: getApiErrorMessage(error, "Unable to render the edited CTE scope.") });
      }
    }
  };

  const handleConfirm = async (onConflict: "ask" | "overwrite" | "new_version" = "ask") => {
    const savedEditor = currentEditorState.current;
    const generation = editorGeneration.current;
    const attempt = ++saveSequence.current;
    const isCurrentSave = () => currentEditorState.current.isOpen
      && generation === editorGeneration.current && attempt === saveSequence.current
      && currentEditorState.current.identity === savedEditor.identity
      && currentEditorState.current.sql === savedEditor.sql;
    const normalizedJoins = joins
      .filter(
        (join) =>
          !!join.id &&
          !!join.leftTableId &&
          !!join.rightTableId &&
          !!join.joinType &&
          (!!join.conditions?.length || !!join.sqlPredicate)
      )
      .map((join) => ({
        id: join.id as string,
        sqlPredicate: join.sqlPredicate,
        joinType: join.joinType as "INNER" | "LEFT" | "RIGHT" | "FULL",
        leftTableId: join.leftTableId as string,
        rightTableId: join.rightTableId as string,
        conditions: (join.conditions ?? [])
          .filter(
            (condition) =>
              !!condition.leftColumn &&
              !!condition.operator &&
              !!condition.rightColumn
          )
          .map((condition, index) => ({
            id: `${join.id}-cond-${index + 1}`,
            leftColumn: condition.leftColumn as string,
            operator: condition.operator as string,
            rightColumn: condition.rightColumn as string,
            ...joinConnectorPayload(condition.connector),
          })),
      }))
      .filter((join) => join.conditions.length > 0 || join.sqlPredicate);

    try {
      setIsSaving(true);
      const sql = await executableSql();
      if (!isCurrentSave()) return;
      const result = await dbService.saveDerivedSource({
        ...buildDerivedPayload(),
        derived_source_id: onConflict === "new_version" ? null : buildDerivedPayload().derived_source_id,
        sql_text: sql, on_conflict: onConflict,
      });
      if (!isCurrentSave()) return;
      setNameConflict(null);
      const finalSource: DerivedSource = {
        id: result.derived_source_id,
        projectId: result.project_id ?? activeProjectId ?? null,
        sourceName: result.derived_source_name,
        sqlText: result.sql_text,
        definitionSql: result.definition_sql ?? effectiveSqlExpression,
        queryScope: result.query_scope ?? {},
        semanticBundleId: result.semantic_bundle_id ?? null,
        semanticViewName: result.semantic_view_name ?? null,
        semanticLevel: result.semantic_level ?? null,
        upstreamHash: result.upstream_hash ?? null,
        sourceDependencyHash: result.source_dependency_hash ?? null,
        physicalViewName: result.physical_view_name ?? null,
        purpose: result.purpose ?? null,
        businessDescription: result.business_description ?? null,
        grain: result.grain ?? null,
        keys: result.keys ?? [],
        outputColumns: result.output_columns ?? [],
        columnSemantics: result.column_semantics ?? [],
        semanticProjection: result.semantic_projection ?? {},
        semanticQuality: result.semantic_quality ?? null,
        lineageDepth: result.lineage_depth ?? 0,
        drivingTableId: drivingTable ?? undefined,
        tableIds: selectedTableIds,
        baseSourceTables: result.base_source_tables ?? result.source_tables,
        selectedColumnsByTable,
        parentDerivedSourceIds: selectedTableIds.filter((tableId) => derivedSourceMap.has(tableId)),
        derivedSourceIds: selectedTableIds.filter((tableId) => derivedSourceMap.has(tableId)),
        joins: normalizedJoins,
        filters: filterGroups,
        columns: (result.preview_columns ?? []).map((column) => ({
          name: column.name,
          type: column.data_type,
          isPrimaryKey: Boolean(column.is_primary_key),
          tableId: result.derived_source_id,
          tableName: result.derived_source_name,
        })),
        previewColumns: (result.preview_columns ?? []).map(
          (column: { name: string; data_type: string; is_primary_key?: boolean }) => ({
            name: column.name,
            dataType: column.data_type,
            isPrimaryKey: column.is_primary_key,
          })
        ),
        previewRows: previewRowsState,
      };
      onConfirm(finalSource);
      window.setTimeout(() => refreshAssistantSignals("derived_source_saved"), 0);
      onClose();
    } catch (error) {
      if (!isCurrentSave()) return;
      if (
        error instanceof AppError &&
        error.payload.statusCode === 409 &&
        error.payload.code === "DERIVED_SOURCE_NAME_CONFLICT"
      ) {
        const details = Object.fromEntries(
          (error.payload.details ?? []).map((item) => [item.field ?? "", item.message]),
        );
        setNameConflict({
          existingId: details.existing_derived_source_id ?? "",
          existingName: details.existing_derived_source_name ?? sourceName.trim(),
          existingVersion: Number(details.existing_version ?? 1) || 1,
          suggestedName: details.suggested_name ?? `${sourceName.trim()}_v2`,
        });
        return;
      }
      setNameConflict(null);
      setValidationState({
        type: "error",
        message: getApiErrorMessage(error, "Unable to save the derived source right now."),
      });
    } finally {
      if (generation === editorGeneration.current && attempt === saveSequence.current) setIsSaving(false);
    }
  };

  const statusItems = [
    { label: "Name", active: sourceName.trim().length > 0 },
    { label: `Tables (${selectedTableIds.length})`, active: selectedTableIds.length > 0 },
    { label: `Joins (${joins.length})`, active: joins.length > 0 },
    { label: "Columns", active: selectedColumnEntries.length > 0 || computedColumns.length > 0 },
  ];

  const derivedCloseButtonSx = {
    minWidth: 28,
    width: 28,
    height: 28,
    p: 0,
    fontSize: 14,
    lineHeight: 1,
    boxShadow: "none",
    color: "var(--aia-button-color)",
    border: "none",
    backgroundColor: "transparent",
    "&:hover": {
      color: "var(--aia-button-color)",
      border: "none",
      backgroundColor: "color-mix(in srgb, var(--aia-button-color) 6%, transparent)",
    },
  } as const;

  const derivedPrimaryButtonColors = {
    customBackgroundColor: "var(--aia-primary-bg-color)",
    customColor: "var(--aia-primary-bg-text-color)",
    customBorderColor: "var(--aia-primary-bg-color)",
    customHoverBackgroundColor: "var(--aia-primary-bg-hover-color)",
  } as const;
  const assistantDockWidth =
    isAssistantOpen && !isMobile && !isTablet ? effectiveSidebarWidth : 0;

  return (
    <AiaDialog
      open={isOpen}
      onClose={onClose}
      maxWidth="xl"
      fullWidth
      // The dialog's focus trap pulls focus back from the docked chat panel, so the
      // chat could not be typed in. Let focus leave the dialog while the chat is open.
      disableEnforceFocus={isAssistantOpen}
      sx={{
        right: `${assistantDockWidth}px`,
        transition: "right 220ms ease",
        "& .MuiDialog-paper": {
          height: "90vh",
          maxWidth: assistantDockWidth
            ? `min(1536px, calc(100vw - ${assistantDockWidth + 48}px))`
            : undefined,
          borderRadius: "16px",
          overflow: "hidden",
          display: "flex",
          flexDirection: "column",
        },
      }}
    >
      <AiaBox sx={{ p: 3, borderBottom: "1px solid #f1f5f9" }}>
        <AiaBox sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 2 }}>
          <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.5, minWidth: 0, flex: 1 }}>
            <AddCircleIcon
              sx={{
                fontSize: "calc(var(--aia-card-title-font-size) + 8px)",
                color: "var(--aia-card-title-color)",
                flexShrink: 0,
              }}
              aria-hidden
            />
            <AiaBox sx={{ minWidth: 0 }}>
              <AiaText
                sx={{
                  ...textStyleCssVars("cardTitle"),
                  textTransform: "capitalize",
                  letterSpacing: "-0.01em",
                }}
              >
                {editingSource ? "Edit CTE" : "Create CTE"}
              </AiaText>
              <AiaText
                sx={{
                  ...textStyleCssVars("secondaryText"),
                  mt: 0.25,
                  display: "block",
                }}
              >
                {editingSource
                  ? "Update this CTE from selected tables, joins, and chosen columns."
                  : "Build a CTE source from selected tables, joins, and chosen columns."}
              </AiaText>
              {editingSource ? (
                <AiaText
                  sx={{
                    ...textStyleCssVars("secondaryText"),
                    mt: 0.25,
                    display: "block",
                  }}
                >
                  {formatDerivedSourceSummary(editingSource)}
                </AiaText>
              ) : null}
            </AiaBox>
            <AiaBox sx={{ display: "flex", gap: 1, ml: 3, flexWrap: "wrap", flexShrink: 0 }}>
              {statusItems.map((item) => (
                <AiaChip
                  key={item.label}
                  label={item.label}
                  size="small"
                  color={item.active ? "success" : "secondary"}
                  customBackgroundColor={item.active ? "#ecfdf5" : "#f1f5f9"}
                  customColor={item.active ? "#059669" : "#64748b"}
                  customBorderColor={item.active ? "#bbf7d0" : "#e2e8f0"}
                />
              ))}
            </AiaBox>
          </AiaBox>
          <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1, flexShrink: 0 }}>
            <AiaButton
              variant="contained"
              size="small"
              onClick={() => startTour("sttm-derived-table")}
              aria-label="Start Add Derived Table tour guide"
              sx={{
                textTransform: "none",
                fontWeight: 700,
                fontSize: 13,
                borderRadius: "10px",
                px: 1.5,
                py: 0.6,
                minHeight: 34,
                backgroundColor: "var(--aia-primary-bg-color)",
                color: "var(--aia-primary-bg-text-color)",
                boxShadow: "none",
                "&:hover": {
                  backgroundColor: "var(--aia-primary-bg-hover-color)",
                },
              }}
            >
              Tour Guide
            </AiaButton>
            <AiaButton
              variant="text"
              size="small"
              onClick={onClose}
              sx={derivedCloseButtonSx}
              aria-label="Close"
            >
              ✕
            </AiaButton>
          </AiaBox>
        </AiaBox>
      </AiaBox>

      <AiaBox sx={{ display: "flex", flex: 1, minHeight: 0 }}>
        <AiaBox
          sx={{
            width: 300,
            borderRight: "1px solid #e2e8f0",
            display: "flex",
            flexDirection: "column",
            bgcolor: "#ffffff",
            overflowX: "hidden",
          }}
        >
          <AiaBox
            sx={{ p: 2, borderBottom: "1px solid #e2e8f0", flexShrink: 0 }}
            data-tour={TOUR_TARGETS.derivedSourceName}
          >
            <AiaText sx={{ ...DERIVED_SIDEBAR_SECTION_LABEL_SX, mb: 0.75 }}>CTE Source Name</AiaText>
            <AiaInput
              fullWidth
              value={sourceName}
              disabled={isSaving}
              onChange={setSourceName}
              placeholder="e.g. vw_customer_orders"
            />
          </AiaBox>

          <AiaBox
            sx={{ p: 2, flex: 1, overflowY: "auto", overflowX: "hidden", minWidth: 0 }}
            data-tour={TOUR_TARGETS.derivedAvailableTables}
          >
            <AiaText sx={{ ...DERIVED_SIDEBAR_SECTION_LABEL_SX, mb: 0.75 }}>Available Tables</AiaText>
            <AiaBox>
              {availableTables.map((table) => {
                const isActive = selectedTableIds.includes(table.id as string);
                const isDriving = drivingTable === table.id;
                const selectedCount = selectedColumnsByTable[table.id as string]?.length ?? 0;
                return (
                  <AvailableTableRow
                    key={table.id}
                    table={table}
                    isActive={isActive}
                    isDriving={isDriving}
                    selectedCount={selectedCount}
                    onToggle={() => toggleTableSelection(table.id as string)}
                    onSetDriving={() => {
                      if (!allowBuilderChange()) return;
                      if (activeScope && table.id !== drivingTable) {
                        setValidationState({ type: "error", message: "Change the imported FROM relation in SQL and apply it to preserve join direction and row population." });
                        return;
                      }
                      setDrivingTable(table.id as string);
                    }}
                  />
                );
              })}
            </AiaBox>
          </AiaBox>
        </AiaBox>

        <AiaBox sx={{ flex: 1, display: "flex", flexDirection: "column", minWidth: 0, minHeight: 0 }}>
          <AiaBox sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
          <AiaBox sx={{ display: "flex", flexDirection: "column", bgcolor: "#ffffff", borderBottom: "1px solid #e2e8f0" }}>
            <AiaBox sx={{ display: "flex", borderBottom: "1px solid #e2e8f0", px: 3, pt: 2, gap: 3, bgcolor: "#ffffff" }}>
              <AiaBox
                onClick={() => setActiveTab("SQL")}
                data-tour={TOUR_TARGETS.derivedSqlViewTab}
                sx={{
                  pb: 1.5,
                  borderBottom: activeTab === "SQL" ? "2px solid #22c55e" : "2px solid transparent",
                  cursor: "pointer",
                }}
              >
                <AiaText sx={{ fontSize: 13, fontWeight: 700, color: activeTab === "SQL" ? "#0f172a" : "#64748b" }}>
                  SQL View
                </AiaText>
              </AiaBox>
              <AiaBox
                onClick={() => setActiveTab("Preview")}
                data-tour={TOUR_TARGETS.derivedColumnsPreviewTab}
                sx={{
                  pb: 1.5,
                  borderBottom: activeTab === "Preview" ? "2px solid #22c55e" : "2px solid transparent",
                  cursor: "pointer",
                }}
              >
                <AiaText sx={{ fontSize: 13, fontWeight: 700, color: activeTab === "Preview" ? "#0f172a" : "#64748b" }}>
                  Resulting Columns Preview
                </AiaText>
              </AiaBox>
            </AiaBox>

            <AiaBox sx={{ flex: 1, minHeight: 0, p: 3, width: "100%" }}>
              {activeTab === "SQL" ? (
                <AiaBox sx={{ display: "flex", flexDirection: "column", gap: 1.5, width: "100%" }}>
                  {projectionResult.error ? <AiaText sx={{ color: "#b91c1c", fontSize: 12 }}>{projectionResult.error}</AiaText> : null}
                  {incompleteColumnCatalog ? <AiaText sx={{ color: "#b45309", fontSize: 12 }}>Source columns are still loading. The complete SQL is preserved; output-selection edits require the complete column catalog.</AiaText> : null}
                  {customSql && !sqlSynchronized ? <AiaText sx={{ color: "#b45309", fontSize: 12 }}>SQL has unapplied edits. Apply to builder before changing visual controls.</AiaText> : null}
                  {validationState ? (
                    <AiaBox
                      sx={{
                        px: 1.5,
                        py: 1,
                        borderRadius: 1.5,
                        backgroundColor: validationState.type === "success" ? "rgba(34,197,94,0.12)" : "rgba(239,68,68,0.12)",
                        color: validationState.type === "success" ? "#166534" : "#b91c1c",
                        fontSize: 12,
                        fontWeight: 600,
                      }}
                    >
                      {validationState.message}
                    </AiaBox>
                  ) : null}
                  <AiaBox sx={{ display: "flex", gap: 1, flexWrap: "wrap", alignItems: "center" }}>
                    <AiaButton
                      variant="outlined"
                      size="small"
                      color="primary"
                      onClick={handleApplySqlToBuilder}
                      disabled={isApplying || isSaving}
                      customBorderColor="var(--aia-primary-bg-color)"
                      customColor="var(--aia-primary-bg-color)"
                    >
                      Apply To Builder
                    </AiaButton>
                  </AiaBox>
                  <AiaBox sx={{ width: '100%', flexShrink: 0 }}>
                    <SqlEditor
                      value={effectiveSqlExpression}
                      readOnly={isSaving}
                      onChange={(text) => {
                        hydrationSequence.current += 1;
                        setIsApplying(false);
                        setSqlSynchronized(false);
                        setCustomSql(text);
                        setValidationState(null);
                        setSqlExplicitlyCleared(text.length === 0);
                      }}
                      title="SQL View"
                      completionCandidates={sqlCompletionCandidates}
                      placeholder="-- Paste, upload, or build SQL here"
                      showCopy
                      showUpload
                      showFunctionLibrary
                      functionLibraryTourTargets={{
                        root: TOUR_TARGETS.derivedFunctionLibraryRoot,
                        library: TOUR_TARGETS.derivedFunctionLibrary,
                        panel: TOUR_TARGETS.derivedFunctionPanel,
                      }}
                      minHeight={SQL_EDITOR_DERIVED_HEIGHT}
                      maxHeight={SQL_EDITOR_DERIVED_HEIGHT}
                      sx={{ width: '100%' }}
                      onUpload={async (content, fileName) => {
                        setCustomSql(content);
                        setSqlExplicitlyCleared(false);
                        setSqlSynchronized(false);
                        executableScope.current = null;
                        const applied = await applySqlHydration(content, { preserveManualName: false });
                        if (applied) setValidationState({
                          type: "success",
                          message: `Loaded SQL from ${fileName} and synced it to the builder.`,
                        });
                      }}
                      onUploadError={() => {
                        setValidationState({
                          type: "error",
                          message: "Unable to read that SQL file.",
                        });
                      }}
                      onCopySuccess={() => {
                        setValidationState({
                          type: "success",
                          message: "SQL copied to clipboard.",
                        });
                      }}
                      onCopyError={() => {
                        setValidationState({
                          type: "error",
                          message: "Unable to copy the SQL right now.",
                        });
                      }}
                    />
                  </AiaBox>
                  <AiaBox sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
                    {detectedFunctions.length > 0 ? (
                      <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                        <AiaText sx={{ fontSize: 11, color: "#94a3b8", fontWeight: 700 }}>
                          FUNCTIONS
                        </AiaText>
                        {detectedFunctions.map((fn) => (
                          <AiaBox
                            key={`${fn.category}-${fn.name}`}
                            sx={{
                              px: 1,
                              py: 0.3,
                              borderRadius: "999px",
                              backgroundColor: "rgba(59,130,246,0.18)",
                              color: "#bfdbfe",
                              fontSize: 10,
                              fontWeight: 700,
                            }}
                          >
                            {fn.name}
                          </AiaBox>
                        ))}
                      </AiaBox>
                    ) : null}
                    {(queryClauses.groupBy.length > 0 || queryClauses.orderBy.length > 0 || queryClauses.having) ? (
                      <AiaBox sx={{ display: "flex", gap: 2, flexWrap: "wrap" }}>
                        {queryClauses.groupBy.length > 0 ? (
                          <AiaText sx={{ fontSize: 11, color: "#cbd5e1" }}>
                            <strong>GROUP BY:</strong> {queryClauses.groupBy.join(", ")}
                          </AiaText>
                        ) : null}
                        {queryClauses.having ? (
                          <AiaText sx={{ fontSize: 11, color: "#cbd5e1" }}>
                            <strong>HAVING:</strong> {queryClauses.having}
                          </AiaText>
                        ) : null}
                        {queryClauses.orderBy.length > 0 ? (
                          <AiaText sx={{ fontSize: 11, color: "#cbd5e1" }}>
                            <strong>ORDER BY:</strong> {queryClauses.orderBy.join(", ")}
                          </AiaText>
                        ) : null}
                      </AiaBox>
                    ) : null}
                    {computedColumns.length > 0 ? (
                      <AiaBox sx={{ display: "flex", gap: 1, flexWrap: "wrap" }}>
                        {computedColumns.map((column) => (
                          <AiaBox
                            key={column.alias}
                            sx={{
                              px: 1,
                              py: 0.4,
                              borderRadius: 1,
                              backgroundColor: "rgba(148,163,184,0.16)",
                              color: "#e2e8f0",
                              fontSize: 10,
                              fontWeight: 600,
                            }}
                            title={column.expression}
                          >
                            {column.alias}
                          </AiaBox>
                        ))}
                      </AiaBox>
                    ) : null}
                  </AiaBox>
                </AiaBox>
              ) : (
                <AiaBox
                  sx={{
                    height: "100%",
                    bgcolor: "#ffffff",
                    borderRadius: 2,
                    border: "1px solid #e5e7eb",
                    display: "flex",
                    flexDirection: "column",
                    overflow: "hidden",
                  }}
                >
                  {previewColumnsState.length === 0 ? (
                    <AiaBox sx={{ p: 2.5 }}>
                      <AiaText sx={{ fontSize: 13, color: "#94a3b8" }}>
                        Validate the SQL to preview the resulting schema and sample rows from Snowflake.
                      </AiaText>
                    </AiaBox>
                  ) : (
                    <>
                      <AiaBox
                        sx={{
                          px: 2,
                          py: 1.5,
                          borderBottom: "1px solid #e5e7eb",
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 2,
                          flexWrap: "wrap",
                        }}
                      >
                        <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                          <AiaText
                            sx={{
                              fontSize: 11,
                              fontWeight: 700,
                              color: "#94a3b8",
                              letterSpacing: "0.05em",
                            }}
                          >
                            SOURCES:
                          </AiaText>
                          {selectedTables.map((table) => (
                            <AiaBox
                              key={table.id}
                              sx={{
                                px: 1.5,
                                py: 0.25,
                                borderRadius: "12px",
                                border: "1px solid #bfdbfe",
                                color: "#3b82f6",
                                fontSize: 11,
                                fontWeight: 600,
                              }}
                            >
                              {table.name}
                            </AiaBox>
                          ))}
                        </AiaBox>
                        <AiaText sx={{ fontSize: 11, color: "#94a3b8", fontWeight: 600 }}>
                          {previewColumnsState.length} columns · {previewRowsState.length} sample rows
                        </AiaText>
                      </AiaBox>

                      <AiaBox sx={{ flex: 1, overflow: "auto" }}>
                          <AiaTable columns={previewColumns}>
                            {previewRows.map((row) => (
                              <tr key={row.index} style={{ borderBottom: "1px solid #f1f5f9" }}>
                                {previewColumns.map((column) => {
                                const typedRow = row as Record<string, unknown>;
                                const value = typedRow[column.key as string];
                                const renderedValue =
                                  value === null || value === undefined
                                    ? ""
                                    : typeof value === "string" || typeof value === "number" || typeof value === "boolean"
                                      ? String(value)
                                      : JSON.stringify(value);
                                return (
                                  <td
                                    key={`${row.index}-${column.key}`}
                                    style={{
                                      padding: "12px 16px",
                                      fontSize: 13,
                                      color: column.key === "index" ? "#94a3b8" : "#0f172a",
                                      whiteSpace: "nowrap",
                                    }}
                                  >
                                    {renderedValue}
                                  </td>
                                );
                              })}
                            </tr>
                          ))}
                        </AiaTable>
                      </AiaBox>
                    </>
                  )}
                </AiaBox>
              )}
            </AiaBox>
          </AiaBox>

          <AiaBox sx={{ px: 3, py: 3, borderBottom: "1px solid #e2e8f0" }}>
            <div className="canvas-area">
              <div ref={relationshipHeaderRef} className="canvas-area__header">
                <div className="canvas-area__title">
                  <AllInclusiveIcon
                    sx={{
                      fontSize: "calc(var(--aia-card-title-font-size) + 2px)",
                      color: "var(--aia-card-title-color)",
                      flexShrink: 0,
                    }}
                    aria-hidden
                  />
                  <AiaText sx={{ ...sttmSelectTablesTitleSx, textTransform: "capitalize" }}>
                    Table relationships
                  </AiaText>
                  <AiaChip
                    size="small"
                    color="primary"
                    label={joins.length === 1 ? "1 join" : `${joins.length} joins`}
                  />
                </div>
                <AiaButton
                  size="small"
                  variant="outlined"
                  startIcon={<AllInclusiveIcon sx={{ fontSize: 18 }} />}
                  onClick={() => {
                    setEditingJoin(null);
                    setJoinFilterPair(null);
                    setIsJoinDefinitionsOpen(true);
                  }}
                  disabled={selectedTables.length === 0 || isApplying || Boolean(customSql && !sqlSynchronized)}
                  sx={{ minWidth: 0, boxShadow: "none" }}
                  customBorderColor="var(--aia-state-success-color)"
                  customColor="var(--aia-state-success-color)"
                  customHoverBackgroundColor="var(--aia-state-success-hover-bg)"
                >
                  Join Definition
                </AiaButton>
              </div>

              <div className="canvas-area__flow-host" style={{ height: flowHostHeight }}>
                {nodes.length === 0 ? (
                  <div className="canvas-area__empty" aria-hidden>
                    <div className="canvas-area__empty-inner">
                      Select one or more source tables from the left. They will appear here for join design and column selection.
                    </div>
                  </div>
                ) : null}
                <RelationshipFlowView
                  nodes={nodes}
                  edges={edges}
                  onNodesChange={onNodesChange}
                  onEdgesChange={onEdgesChange}
                  onConnect={onConnect}
                />
              </div>

              <AiaResizeHandle
                className="canvas-area__resize-handle"
                direction="vertical"
                onMouseDown={handleCanvasResizeMouseDown}
              />

              <div ref={relationshipLegendRef} className="canvas-legend">
                <div className="canvas-legend__row">
                  <span className="canvas-legend__label">LEGEND:</span>
                  {JOIN_LEGEND.map((item) => (
                    <AiaChip
                      key={item.label}
                      label={item.label}
                      size="small"
                      customColor={item.bg}
                      customBackgroundColor={`color-mix(in srgb, ${item.bg} 12%, #ffffff)`}
                      customBorderColor={`color-mix(in srgb, ${item.bg} 30%, #ffffff)`}
                    />
                  ))}
                  <span className="canvas-legend__hint">
                    <span className="canvas-legend__dash" />
                    No join — click Join Definition or connect column handles
                  </span>
                  <span className="canvas-legend__key">
                    <KeyIcon sx={{ fontSize: 18, color: "#ca8a04" }} />
                    Primary Key
                  </span>
                  <span className="canvas-legend__key">
                    <LinkIcon sx={{ fontSize: 18, color: "#9ca3af" }} />
                    Foreign Key
                  </span>
                </div>
              </div>
            </div>
          </AiaBox>

          <AiaBox sx={{ p: 3, borderBottom: "1px solid #e2e8f0" }}>
            {rawFilterMode ? <>
              <AiaText sx={{ fontWeight: 700, mb: 1 }}>WHERE predicate</AiaText>
              <AiaInput multiline minRows={4} fullWidth value={filterSql}
                disabled={Boolean(customSql && !sqlSynchronized) || isApplying}
                onChange={setFilterSql} />
              <AiaText sx={{ fontSize: 12, color: "#64748b", mt: 1 }}>The complete scope-owned condition, including functions and literal types, is editable here.</AiaText>
            </> : <AiaBox component="fieldset" disabled={Boolean(customSql && !sqlSynchronized) || isApplying}
              sx={{ border: 0, m: 0, p: 0, minWidth: 0 }}><FilterConditions
              tables={selectedTables}
              initialGroups={filterGroups}
              previewSql={effectiveSqlExpression}
              previewLabel="DERIVED SOURCE SQL PREVIEW"
              showPreview={false}
              onQueryChange={({ groups, whereSql }) => {
                if (JSON.stringify(groups) === JSON.stringify(filterGroups)) return;
                setFilterGroups(groups);
                const qualifiers = new Map(selectedTables.map((table) => [
                  `${table.schema}.${table.name}`.toUpperCase(), tableAliasById[table.id as string],
                ]));
                setFilterSql(whereSql.replace(
                  /'(?:''|[^'])*'|--[^\r\n]*|\/\*[\s\S]*?\*\/|\b[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*(?=\.)/g,
                  (token) => qualifiers.get(token.toUpperCase()) ?? token,
                ));
                if (!whereSql) {
                  setValidationState((prev) =>
                    prev?.type === "success" ? { type: "success", message: "Query builder updated." } : prev
                  );
                }
              }}
            /></AiaBox>}
          </AiaBox>
          </AiaBox>
        </AiaBox>
      </AiaBox>

      <AiaBox
        sx={{
          px: 3,
          py: 2.25,
          borderTop: "1px solid #f1f5f9",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
        }}
      >
        <AiaText sx={{ fontSize: 12, color: "#64748b" }}>
          {selectedColumnEntries.length} columns selected · {joins.length} joins configured
        </AiaText>
        <AiaBox sx={{ display: "flex", gap: 1.5 }}>
          <AiaButton
            variant="outlined"
            size="large"
            onClick={onClose}
            customBorderColor="var(--aia-primary-bg-color)"
            customColor="var(--aia-primary-bg-color)"
          >
            Cancel
          </AiaButton>
          <AiaButton
            variant="contained"
            size="large"
            color="primary"
            onClick={handleValidateSql}
            disabled={!selectedTableIds.length || isValidating || isApplying || Boolean(sqlSynchronized && projectionResult.error)}
            startIcon={isValidating ? <AiaCircularProgress size={16} color="inherit" /> : undefined}
            data-tour={TOUR_TARGETS.derivedValidateSql}
            {...derivedPrimaryButtonColors}
          >
            {isValidating ? "Validating..." : "Validate SQL"}
          </AiaButton>
          <AiaButton
            variant="contained"
            size="large"
            color="primary"
            onClick={() => void handleConfirm()}
            data-tour={TOUR_TARGETS.derivedAddTable}
            disabled={
              !sourceName.trim() ||
              selectedTableIds.length === 0 ||
              (selectedColumnEntries.length === 0 &&
                computedColumns.length === 0 &&
                previewColumnsState.length === 0) ||
              isSaving || isApplying || Boolean(sqlSynchronized && projectionResult.error)
            }
            {...derivedPrimaryButtonColors}
          >
            {isSaving ? "Saving..." : editingSource ? "Update CTE" : "Create CTE"}
          </AiaButton>
        </AiaBox>
      </AiaBox>

      <JoinDefinitionsModal
        isOpen={isJoinDefinitionsOpen}
        onClose={() => {
          setIsJoinDefinitionsOpen(false);
          setJoinFilterPair(null);
        }}
        joins={
          joinFilterPair
            ? joins.filter((join) => joinFilterPair.joins.some((item) => item.id === join.id))
            : joins
        }
        filterLabel={joinFilterPair ? joinPairLabel(joinFilterPair) : undefined}
        onClearFilter={joinFilterPair ? () => setJoinFilterPair(null) : undefined}
        tables={selectedTables}
        drivingTableId={drivingTable}
        recommendations={relationshipCandidates}
        onCreateJoin={() => {
          setEditingJoin(null);
          setIsJoinModalOpen(true);
        }}
        onEditJoin={(join) => {
          setEditingJoin(join);
          setIsJoinModalOpen(true);
        }}
        onDeleteJoin={(joinId) => {
          if (!allowBuilderChange()) return;
          setJoins((prev) => prev.filter((item) => item.id !== joinId));
        }}
        onAcceptRecommendation={(join) => {
          setJoins((prev) => {
            const next = prev.filter((item) => item.id !== join.id);
            return [
              ...next,
              {
                ...join,
                source: join.source ?? "SEMANTIC_VIEW",
                reviewRequired: false,
                locked: join.locked ?? false,
              },
            ];
          });
          acceptRelationshipCandidate(join);
        }}
      />

      <JoinModal
        isOpen={isJoinModalOpen}
        onClose={() => {
          setIsJoinModalOpen(false);
          setEditingJoin(null);
        }}
        onBack={() => {
          setIsJoinModalOpen(false);
          setEditingJoin(null);
          setIsJoinDefinitionsOpen(true);
        }}
        tables={selectedTables}
        drivingTableIdOverride={drivingTable}
        editingJoin={editingJoin}
        allowSqlPredicate
        confirmAddsJoin={
          !!editingJoin && !joins.some((item) => item.id === editingJoin.id)
        }
        onConfirm={(join: JoinConfig) => {
          if (!allowBuilderChange()) return;
          const normalizedJoin = join.sqlPredicate ? join : orientJoinAroundDrivingTable(join, drivingTable);
          setJoins((prev) => {
            if (prev.some((item) => item.id === join.id)) return prev.map((item) => item.id === join.id ? normalizedJoin : item);
            return [...prev, normalizedJoin];
          });
        }}
      />

      <WorkspaceRemoveConfirmDialog
        open={pendingPairDelete !== null}
        kind="join"
        mode="selected"
        count={pendingPairDelete?.joins.length ?? 0}
        onClose={() => setPendingPairDelete(null)}
        onConfirm={() => {
          const removedIds = new Set((pendingPairDelete?.joins ?? []).map((join) => join.id));
          setPendingPairDelete(null);
          if (!allowBuilderChange()) return;
          setJoins((prev) => prev.filter((item) => !removedIds.has(item.id)));
        }}
      />

      <DerivedSourceConflictDialog
        conflict={nameConflict}
        busy={isSaving}
        onClose={() => setNameConflict(null)}
        onSaveAsNewVersion={() => void handleConfirm("new_version")}
        onOverwrite={() => void handleConfirm("overwrite")}
      />
    </AiaDialog>
  );
}
