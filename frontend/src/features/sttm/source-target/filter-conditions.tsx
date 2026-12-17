"use client";
import { useProjectAttributes } from "../mapping/use-project-attributes";
import { referencedSqlProjectValues, resolveProjectValuePlaceholders } from "../mapping/project-attribute-utils";
import { AiaBox } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import type { SxProps, Theme } from "@mui/material/styles";
import type {
  JoinConfig,
  TableMeta,
  RuleLogic,
  RuleCondition,
  RuleGroup,
  RuleNode,
} from "@/features/sttm/types/sttm.types";
import { joinConnectorPayload } from "@/features/sttm/source-target/join-predicate";
import { AiaButton } from "@/components/ui/aia-button";
import { AiaChip } from "@/components/ui/aia-chip";
import { textStyleCssVars } from "@/config/typography-tokens";
import {
  AddIcon,
  FilterListRoundedIcon,
  KeyboardArrowDownRoundedIcon,
  KeyboardArrowRightRoundedIcon,
} from "@/utils/icons";
import { AiaIconButton, AiaResizeHandle } from "@/components/ui";
import { AiaSelect } from "@/components/ui/aia-select";
import { AiaAutocomplete } from "@/components/ui/aia-auto-complete";
import { AiaInput } from "@/components/ui/aia-input";
import { SqlEditor } from "@/components/sql";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";
import { getApiErrorMessage } from "@/api/axiosInstance";
import { dbService } from "@/services/dbService";
import { appendPreviewClauses, type PreviewClauses } from "./query-preview-clauses";
import { readablePreviewSql } from "@/features/sttm/mapping/relation-alias";
import { useAppSelector } from "@/store/hooks";
import { sourcePreparationSignature } from "../shared/validation-context";
import { useSttmBuilderContext } from "@/features/sttm/context/sttm-builder-context";
import { SelectTablesDataPreview } from "./select-tables-data-preview";

export type { RuleLogic, RuleCondition, RuleGroup, RuleNode };

export type GroupByItem = {
  id: string;
  field: string;
};

export type SortDirection = "ASC" | "DESC";

export type OrderByItem = {
  id: string;
  field: string;
  direction: SortDirection;
};

export type QueryBuilderClauses = {
  groups: RuleGroup[];
  whereSql: string;
  groupBy: GroupByItem[];
  orderBy: OrderByItem[];
  groupBySql: string;
  orderBySql: string;
};

export type FilterControlSizes = {
  /** Max width (px) for the field/column select on condition rows */
  fieldSelectMaxPx?: number;
  operatorWidthPx?: number;
  valueMaxPx?: number;
  groupLogicWidthPx?: number;
};

interface FilterConditionsProps {
  tables: TableMeta[];
  /** Full SQL catalog, including currently unselected tables, used for validation and autocomplete. */
  sqlCatalogTables?: TableMeta[];
  /** Optional pixel widths; defaults are compact to match UX (narrower than full flex). */
  controlSizes?: FilterControlSizes;
  onChange?: (groups: RuleGroup[], sql: string) => void;
  onQueryChange?: (payload: QueryBuilderClauses) => void;
  initialGroups?: RuleGroup[];
  initialGroupBy?: string[];
  initialOrderBy?: string[];
  previewSql?: string;
  preservedClauses?: PreviewClauses;
  expandedPreviewSql?: string;
  expandedReferenceReplacements?: Record<string, string>;
  previewRelations?: Array<{ identity: string; alias: string; displaySeed?: string | null }>;
  relationships?: JoinConfig[];
  drivingTableId?: string | null;
  previewLabel?: string;
  showPreview?: boolean;
  /** `data-tour` value for the query preview editor. */
  previewTourTarget?: string;
  /** Extra styles for the "Filter conditions" title (Select Tables passes its title style). */
  titleSx?: Record<string, string | number>;
  /** Validate and hydrate edited preview SQL back into the visual builder. */
  onApplySql?: (sql: string) => void | { message?: string; validationContext?:string } | Promise<void | { message?: string; validationContext?:string }>;
  requireSyncForNext?: boolean;
  previewRevision?: string;
  /**
   * Which part to show. Select Tables puts each part in its own tab; the
   * hidden parts stay mounted so filters, edited SQL and results are kept.
   */
  visibleSection?: FilterConditionsSection;
  /** Called after Validate & Run in the query section returns sample data. */
  onPreviewRun?: () => void;
  /** Opens the query section from the data section's empty state. */
  onOpenQueryPreview?: () => void;
}

export type FilterConditionsSection = "all" | "builder" | "query" | "data" | "lineage";

const HIDDEN_SECTION_STYLE = { display: "none" } as const;

const DEFAULT_CONTROL_SIZES: Required<FilterControlSizes> = {
  fieldSelectMaxPx: 220,
  operatorWidthPx: 76,
  valueMaxPx: 152,
  groupLogicWidthPx: 88,
};
/** Smallest height the filter builder body can be dragged down to. */
const FILTER_BODY_MIN_HEIGHT = 120;
/** Opening height of the filter builder body: five times its old 76px content height. */
const FILTER_BODY_DEFAULT_MIN_HEIGHT = 380;
// The query preview grows with the generated SQL instead of sitting at a fixed
// height, and the user can drag it to any size from the handle below it.
const SOURCE_QUERY_PREVIEW_MIN_HEIGHT = 140;
const SOURCE_QUERY_PREVIEW_MAX_AUTO_HEIGHT = 420;
const SOURCE_QUERY_PREVIEW_LINE_HEIGHT = 21;
/** Toolbar + padding that sit around the SQL text inside the editor panel. */
const SOURCE_QUERY_PREVIEW_CHROME_HEIGHT = 76;

function serializeRuleNode(node: RuleNode): string {
  if (node.type === "condition") {
    return JSON.stringify({
      type: "condition",
      field: node.field,
      operator: node.operator,
      value: node.value,
      valueMode: node.valueMode ?? "literal",
      valueField: node.valueField ?? "",
      secondaryValue: node.secondaryValue ?? "",
      secondaryValueMode: node.secondaryValueMode ?? "literal",
      secondaryValueField: node.secondaryValueField ?? "",
    });
  }

  return JSON.stringify({
    type: "group",
    logic: node.logic,
    children: node.children.map((child) => serializeRuleNode(child)),
  });
}

/**
 * Copies a filter tree. Saved filters (e.g. CTEs from the backend) are not always in
 * the builder's shape, so a group without a `children` list (or using `conditions` /
 * `rules` instead) is read safely rather than crashing the builder.
 */
function cloneRuleNode(node: RuleNode): RuleNode {
  const raw = node as unknown as Record<string, unknown>;
  const childList = [raw.children, raw.conditions, raw.rules].find(Array.isArray) as
    | RuleNode[]
    | undefined;

  if (node.type === "condition" || (node.type !== "group" && !childList)) {
    return {
      ...node,
      type: "condition",
    } as RuleCondition;
  }

  return {
    ...node,
    type: "group",
    logic: node.logic ?? "AND",
    children: (childList ?? []).map((child) => cloneRuleNode(child)) as Array<RuleGroup | RuleCondition>,
  };
}

function cloneRuleGroups(groups: RuleGroup[] | undefined) {
  return (groups ?? []).map((group) => cloneRuleNode(group) as RuleGroup);
}

export function FilterConditions({
  tables,
  sqlCatalogTables,
  controlSizes,
  onChange,
  onQueryChange,
  initialGroups,
  initialGroupBy,
  initialOrderBy,
  previewSql,
  preservedClauses,
  expandedPreviewSql,
  expandedReferenceReplacements,
  previewRelations,
  relationships = [],
  drivingTableId,
  previewLabel = "QUERY PREVIEW",
  showPreview = true,
  previewTourTarget,
  onApplySql,
  requireSyncForNext = false,
  previewRevision = "",
  titleSx,
  visibleSection = "all",
  onPreviewRun,
  onOpenQueryPreview,
}: FilterConditionsProps) {
  const showBuilderSection = visibleSection === "all" || visibleSection === "builder";
  const showQuerySection = visibleSection === "all" || visibleSection === "query";
  const { setSourcePreviewGate, sourceValidationSignature, sourceValidation, activeProjectId, activeSttmId } = useSttmBuilderContext();
  const {projectAttributes, isLoadingProjectAttributes, projectAttributesError, reloadProjectAttributes} = useProjectAttributes(activeProjectId);
  const sourceStructureSignature = useAppSelector(state => sourcePreparationSignature(state.sttmBuilder, false));
  const latestValidationRevision = useRef('');
  const latestReceipt = useRef({contextSignature: '', previewKey: ''});
  const validationSequence = useRef(0);
  useEffect(() => () => { validationSequence.current += 1; }, []);
  const cw = { ...DEFAULT_CONTROL_SIZES, ...controlSizes };

  const selectDensitySx: SxProps<Theme> = {
    "& .MuiOutlinedInput-root": { fontSize: 12 },
    "& .MuiSelect-select": {
      py: "6px !important",
      minHeight: "unset !important",
    },
  };

  const inputDensitySx: SxProps<Theme> = {
    "& .MuiInputBase-input": {
      py: "6px !important",
      fontSize: 12,
      lineHeight: 1.35,
    },
  };

  const fieldAutocompleteSx: SxProps<Theme> = {
    ...selectDensitySx,
    "& .MuiInputBase-input, & .MuiAutocomplete-input": {
      py: "6px !important",
      fontSize: 12,
      lineHeight: 1.35,
    },
  };

  const allFields = useMemo(() => {
    return tables.flatMap((t) => {
      const schema = t.schema ?? "";
      const name = t.name ?? "";
      const cols = t.columns ?? [];
      return cols.map((c) => {
        const colName = c.name ?? "";
        const full = `${schema}.${name}.${colName}`.replace(/\.+/g, ".");
        return {
          value: full,
          label: colName,
          group: name,
        };
      });
    });
  }, [tables]);

  const normalizeFieldValue = React.useCallback(
    (raw: string) => {
      const trimmed = raw.trim();
      if (!trimmed) return "";

      const direct = allFields.find((field) => field.value === trimmed);
      if (direct) return direct.value;

      const unquoted = trimmed.replace(/^"+|"+$/g, "");
      const parts = unquoted.split(".");
      const candidateColumn = (parts[parts.length - 1] || "").replace(/^"+|"+$/g, "");
      if (!candidateColumn) return trimmed;

      const matches = allFields.filter((field) =>
        field.value.toLowerCase().endsWith(`.${candidateColumn.toLowerCase()}`)
      );
      if (matches.length === 1) return matches[0].value;

      return "";
    },
    [allFields]
  );

  const toFieldValue = React.useCallback(
    (val: string | string[]) =>
      normalizeFieldValue(Array.isArray(val) ? val[0] ?? "" : String(val)),
    [normalizeFieldValue]
  );

  const normalizeRuleNode = React.useCallback(
    (node: RuleGroup | RuleCondition): RuleGroup | RuleCondition => {
      if (node.type === "condition") {
        return {
          ...node,
          field: normalizeFieldValue(node.field),
          valueField: node.valueField ? normalizeFieldValue(node.valueField) : node.valueField,
          secondaryValueField: node.secondaryValueField
            ? normalizeFieldValue(node.secondaryValueField)
            : node.secondaryValueField,
        };
      }

      return {
        ...node,
        children: node.children.map((child) => normalizeRuleNode(child)) as Array<
          RuleGroup | RuleCondition
        >,
      };
    },
    [normalizeFieldValue]
  );

  const [rootGroups, _setRootGroups] = useState<RuleGroup[]>(cloneRuleGroups(initialGroups));
  const [previewMode, setPreviewMode] = useState<"runtime" | "expanded">("runtime");  const [previewHeightDelta, setPreviewHeightDelta] = useState(0);
  const [previewOverrides, setPreviewOverrides] = useState<Partial<Record<"runtime" | "expanded", { sql: string; revision: string }>>>({});
  const [isValidatingPreview, setIsValidatingPreview] = useState(false);
  const [isSyncingPreview, setIsSyncingPreview] = useState(false);
  const [syncApplied, setSyncApplied] = useState<string | false>(false);
  const previewEditRevision = useRef(0);
  const [validatedGateKey, setValidatedGateKey] = useState<string | null>(null);
  const [previewValidation, setPreviewValidation] = useState<{
    type: "success" | "error";
    message: string;
  } | null>(null);
  const [validatedPreview, setValidatedPreview] = useState<{
    columns: Array<{ name: string; dataType: string }>;
    rows: Array<Record<string, unknown>>;
  } | null>(null);
  const effectiveSqlCatalog = sqlCatalogTables?.length ? sqlCatalogTables : tables;
  const sqlCompletionCandidates = useMemo(() => {
    const keywords = [
      "SELECT", "FROM", "WHERE", "WITH", "AS", "INNER JOIN", "LEFT JOIN",
      "RIGHT JOIN", "FULL JOIN", "ON", "AND", "OR", "GROUP BY", "HAVING",
      "ORDER BY", "ASC", "DESC", "CASE", "WHEN", "THEN", "ELSE", "END",
    ];
    const identifiers = effectiveSqlCatalog.flatMap((table) => {
      const database = String(table.database ?? "").trim();
      const schema = String(table.schema ?? "").trim();
      const tableName = String(table.name ?? "").trim();
      const qualifiedTable = [database, schema, tableName].filter(Boolean).join(".");
      const schemaTable = [schema, tableName].filter(Boolean).join(".");
      const columns = (table.columns ?? []).flatMap((column) => {
        const name = String(column.name ?? "").trim();
        if (!name) return [];
        return [
          name,
          tableName ? `${tableName}.${name}` : "",
          schemaTable ? `${schemaTable}.${name}` : "",
          qualifiedTable ? `${qualifiedTable}.${name}` : "",
        ].filter(Boolean);
      });
      return [database, schema, tableName, schemaTable, qualifiedTable, ...columns].filter(Boolean);
    });
    return Array.from(new Set([...keywords, ...identifiers]));
  }, [effectiveSqlCatalog]);
  const [activeTab, setActiveTab] = useState<"filters" | "grouping" | "sorting">("filters");
  const [isFiltersExpanded, setIsFiltersExpanded] = useState(true);
  // null keeps the body sized to its content; dragging the handle below it pins
  // an explicit height, the same way the relationships canvas resizes.
  const [filterBodyHeight, setFilterBodyHeight] = useState<number | null>(null);
  const filterBodyRef = useRef<HTMLDivElement>(null);
  const [groupByItems, setGroupByItems] = useState<GroupByItem[]>(
    (initialGroupBy ?? []).map((field) => ({
      id: Math.random().toString(36).slice(2, 9),
      field,
    }))
  );
  const [orderByItems, setOrderByItems] = useState<OrderByItem[]>(
    (initialOrderBy ?? []).map((value) => {
      const match = value.trim().match(/^(.*?)(?:\s+(ASC|DESC))?$/i);
      return {
        id: Math.random().toString(36).slice(2, 9),
        field: match?.[1]?.trim() ?? value,
        direction: (match?.[2]?.toUpperCase() as SortDirection | undefined) ?? "ASC",
      };
    })
  );

  React.useEffect(() => {
    if (initialGroups) {
      const normalized = cloneRuleGroups(initialGroups).map(
        (group) => normalizeRuleNode(group) as RuleGroup
      );
      _setRootGroups((prev) => {
        const prevSignature = prev.map((group) => serializeRuleNode(group)).join("|");
        const nextSignature = normalized.map((group) => serializeRuleNode(group)).join("|");
        return prevSignature === nextSignature ? prev : normalized;
      });
    }
  }, [initialGroups, normalizeRuleNode]);

  React.useEffect(() => {
    const next = initialGroupBy ?? [];
    setGroupByItems((prev) => {
      const currentFields = prev.map((item) => item.field);
      if (
        currentFields.length === next.length &&
        currentFields.every((field, index) => field === next[index])
      ) {
        return prev;
      }
      return next.map((field) => ({
        id: Math.random().toString(36).slice(2, 9),
        field: normalizeFieldValue(field),
      }));
    });
  }, [initialGroupBy, normalizeFieldValue]);

  React.useEffect(() => {
    const next = (initialOrderBy ?? []).map((value) => {
      const match = value.trim().match(/^(.*?)(?:\s+(ASC|DESC))?$/i);
      return {
        field: match?.[1]?.trim() ?? value,
        direction: (match?.[2]?.toUpperCase() as SortDirection | undefined) ?? "ASC",
      };
    });
    setOrderByItems((prev) => {
      const same =
        prev.length === next.length &&
        prev.every(
          (item, index) =>
            item.field === next[index]?.field && item.direction === next[index]?.direction
        );
      if (same) return prev;
      return next.map((item) => ({
        id: Math.random().toString(36).slice(2, 9),
        field: normalizeFieldValue(item.field),
        direction: item.direction,
      }));
    });
  }, [initialOrderBy, normalizeFieldValue]);

  const generateSQL = React.useCallback((node: RuleNode, level: number = 0): string => {
    const indent = "  ".repeat(level);
    if (node.type === "condition") {
      const formatLiteral = (raw: string) => {
        const trimmed = raw.trim();
        if (!trimmed) return "''";
        if (
          /^'.*'$/.test(trimmed) ||
          /^-?\d+(\.\d+)?$/.test(trimmed) ||
          /^(true|false|null)$/i.test(trimmed)
        ) {
          return trimmed;
        }
        return `'${trimmed.replace(/'/g, "''")}'`;
      };

      const resolveValue = (
        mode: "literal" | "field" | undefined,
        literal: string | undefined,
        field: string | undefined,
      ) => {
        if (mode === "field" && field) return field;
        return formatLiteral(literal ?? "");
      };

      const operator = node.operator.toUpperCase();
      if (["IS NULL", "IS NOT NULL"].includes(operator)) {
        return `${indent}${node.field} ${operator}`;
      }
      if (["BETWEEN", "NOT BETWEEN"].includes(operator)) {
        return `${indent}${node.field} ${operator} ${resolveValue(
          node.valueMode,
          node.value,
          node.valueField,
        )} AND ${resolveValue(
          node.secondaryValueMode,
          node.secondaryValue,
          node.secondaryValueField,
        )}`;
      }
      if (["IN", "NOT IN"].includes(operator)) {
        const values = node.value
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean)
          .map((item) => formatLiteral(item))
          .join(", ");
        return `${indent}${node.field} ${operator} (${values || "''"})`;
      }
      return `${indent}${node.field} ${operator} ${resolveValue(
        node.valueMode,
        node.value,
        node.valueField,
      )}`;
    }

    const childParts = node.children
      .map((c) => generateSQL(c, level + 1))
      .filter((part) => part.trim() !== "");
    if (childParts.length === 0) return "";

    const logicMap = { AND: " AND ", OR: " OR ", NOT: " AND NOT " };
    const joinStr = `\n${indent}${logicMap[node.logic]}\n`;
    const childrenSql = childParts.join(joinStr);

    const logicName =
      node.logic === "AND" ? "All" : node.logic === "OR" ? "Any" : "None";
    const header = `${indent}-- Group (${logicName} conditions)\n`;

    return `${header}${indent}(\n${childrenSql}\n${indent})`;
  }, []);

  const filterEditRevision = useRef(0);
  const queryEditRevision = useRef(0);
  const emittedFilterRevision = useRef(0);
  const emittedQueryRevision = useRef(0);
  const onChangeRef = React.useRef(onChange);
  React.useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);

  const onQueryChangeRef = React.useRef(onQueryChange);
  React.useEffect(() => {
    onQueryChangeRef.current = onQueryChange;
  }, [onQueryChange]);

  React.useEffect(() => {
    if (emittedFilterRevision.current === filterEditRevision.current) return;
    emittedFilterRevision.current = filterEditRevision.current;
    const sql = rootGroups.map((g) => generateSQL(g, 0)).filter((part) => part.trim() !== "").join("\n\nAND\n\n");
    onChangeRef.current?.(rootGroups, sql);
  }, [rootGroups, generateSQL]);

  const groupBySql = useMemo(
    () => groupByItems.map((item) => item.field).filter(Boolean).join(", "),
    [groupByItems]
  );

  const orderBySql = useMemo(
    () =>
      orderByItems
        .filter((item) => item.field)
        .map((item) => `${item.field} ${item.direction}`)
        .join(", "),
    [orderByItems]
  );

  React.useEffect(() => {
    if (emittedQueryRevision.current === queryEditRevision.current) return;
    emittedQueryRevision.current = queryEditRevision.current;
    const whereSql = rootGroups.map((g) => generateSQL(g, 0)).filter((part) => part.trim() !== "").join("\n\nAND\n\n");
    onQueryChangeRef.current?.({
      groups: rootGroups,
      whereSql,
      groupBy: groupByItems,
      orderBy: orderByItems,
      groupBySql,
      orderBySql,
    });
  }, [generateSQL, groupByItems, groupBySql, orderByItems, orderBySql, rootGroups]);

  const setRootGroups = (valOrUpdater: React.SetStateAction<RuleGroup[]>) => {
    filterEditRevision.current += 1;
    queryEditRevision.current += 1;
    _setRootGroups(valOrUpdater);
  };

  const generateId = () => Math.random().toString(36).substring(2, 9);

  const updateNode = (
    nodes: RuleNode[],
    id: string,
    updater: (node: RuleNode) => RuleNode
  ): RuleNode[] => {
    return nodes.map((node) => {
      if (node.id === id) {
        return updater(node);
      }
      if (node.type === "group") {
        return {
          ...node,
          children: updateNode(node.children, id, updater),
        };
      }
      return node;
    });
  };

  const removeNode = (nodes: RuleNode[], id: string): RuleNode[] => {
    return nodes
      .filter((n) => n.id !== id)
      .map((node) => {
        if (node.type === "group") {
          return {
            ...node,
            children: removeNode(node.children, id),
          };
        }
        return node;
      });
  };

  const addNodeToGroup = (
    nodes: RuleNode[],
    groupId: string,
    newNode: RuleNode
  ): RuleNode[] => {
    return nodes.map((node) => {
      if (node.id === groupId && node.type === "group") {
        return {
          ...node,
          children: [...node.children, newNode],
        };
      }
      if (node.type === "group") {
        return {
          ...node,
          children: addNodeToGroup(node.children, groupId, newNode),
        };
      }
      return node;
    });
  };

  const handleUpdateLogic = (id: string, logic: RuleLogic) => {
    setRootGroups(
      (prev) =>
        updateNode(prev, id, (n) => ({ ...n, logic } as RuleGroup)) as RuleGroup[]
    );
  };

  const handleUpdateCondition = (
    id: string,
    updates: Partial<RuleCondition>
  ) => {
    setRootGroups(
      (prev) =>
        updateNode(prev, id, (n) => ({ ...n, ...updates } as RuleCondition)) as RuleGroup[]
    );
  };

  const handleDelete = (id: string) => {
    setRootGroups((prev) => removeNode(prev, id) as RuleGroup[]);
  };

  const handleAddCondition = (groupId: string) => {
    setRootGroups(
      (prev) =>
        addNodeToGroup(prev, groupId, {
          id: generateId(),
          type: "condition",
          field: allFields[0]?.value || "",
          operator: "=",
          value: "",
          valueMode: "literal",
        }) as RuleGroup[]
    );
  };

  const handleAddGroup = (groupId: string) => {
    setRootGroups(
      (prev) =>
        addNodeToGroup(prev, groupId, {
          id: generateId(),
          type: "group",
          logic: "AND",
          children: [],
        }) as RuleGroup[]
    );
  };

  const handleAddRootGroup = () => {
    setRootGroups((prev) => [
      ...prev,
      {
        id: generateId(),
        type: "group",
        logic: "AND",
        children: [],
      },
    ]);
  };

  const handleAddGroupBy = () => {
    queryEditRevision.current += 1;
    setGroupByItems((prev) => [
      ...prev,
      {
        id: generateId(),
        field: allFields[0]?.value || "",
      },
    ]);
  };

  const handleUpdateGroupBy = (id: string, field: string) => {
    queryEditRevision.current += 1;
    setGroupByItems((prev) =>
      prev.map((item) => (item.id === id ? { ...item, field } : item))
    );
  };

  const handleDeleteGroupBy = (id: string) => {
    queryEditRevision.current += 1;
    setGroupByItems((prev) => prev.filter((item) => item.id !== id));
  };

  const handleAddOrderBy = () => {
    queryEditRevision.current += 1;
    setOrderByItems((prev) => [
      ...prev,
      {
        id: generateId(),
        field: allFields[0]?.value || "",
        direction: "ASC",
      },
    ]);
  };

  const handleUpdateOrderBy = (id: string, updates: Partial<OrderByItem>) => {
    queryEditRevision.current += 1;
    setOrderByItems((prev) =>
      prev.map((item) => (item.id === id ? { ...item, ...updates } : item))
    );
  };

  const handleDeleteOrderBy = (id: string) => {
    queryEditRevision.current += 1;
    setOrderByItems((prev) => prev.filter((item) => item.id !== id));
  };

  const renderNode = (node: RuleNode, prefix: string) => {
    if (node.type === "group") {
      return (
        <AiaBox key={node.id} sx={{ display: "flex", flexDirection: "column" }}>
          <AiaBox
            sx={{
              display: "flex",
              alignItems: "center",
              gap: 1.25,
              width: "100%",
              minHeight: 40,
              py: 0.5,
              borderRadius: 1,
              "&:hover .filter-row-actions, &:focus-within .filter-row-actions": {
                opacity: 1,
                pointerEvents: "auto",
              },
            }}
          >
            <AiaBox sx={{ width: 52, textAlign: "center", color: "#64748b", fontSize: 12, fontWeight: 500 }}>
              {prefix}
            </AiaBox>

            <AiaBox sx={{ width: 12, color: "#cbd5e1", fontSize: 12 }}>▼</AiaBox>

            <AiaBox sx={{ width: cw.groupLogicWidthPx, flexShrink: 0 }}>
              <AiaSelect
                options={[
                  { label: "All", value: "AND" },
                  { label: "Any", value: "OR" },
                  { label: "None", value: "NOT" },
                ]}
                value={node.logic}
                placeholder="All"
                onChange={(val) => handleUpdateLogic(node.id, val as RuleLogic)}
                fullWidth
                sx={{ width: "100%", ...selectDensitySx }}
              />
            </AiaBox>

            <AiaText sx={{ fontSize: 12, color: "#64748b", flexShrink: 0 }}>
              of the conditions in this branch must match
            </AiaText>

            <AiaBox
              className="filter-row-actions"
              sx={{
                display: "flex",
                alignItems: "center",
                gap: 0.75,
                flexShrink: 0,
                ml: "auto",
                opacity: 0,
                pointerEvents: "none",
                transition: "opacity 0.18s ease",
              }}
            >
              <AiaButton
                variant="outlined"
                size="small"
                onClick={() => handleAddCondition(node.id)}
                sx={{ minWidth: 0, boxShadow: "none" }}
                customBorderColor="var(--aia-button-color)"
                customColor="var(--aia-button-color)"
                customHoverBackgroundColor="color-mix(in srgb, var(--aia-button-color) 6%, transparent)"
              >
                + Condition
              </AiaButton>
              <AiaButton
                variant="outlined"
                size="small"
                onClick={() => handleAddGroup(node.id)}
                sx={{ minWidth: 0, boxShadow: "none" }}
                customBorderColor="var(--aia-button-color)"
                customColor="var(--aia-button-color)"
                customHoverBackgroundColor="color-mix(in srgb, var(--aia-button-color) 6%, transparent)"
              >
                + Sub-group
              </AiaButton>
              <AiaButton
                variant="outlined"
                size="small"
                onClick={() => handleDelete(node.id)}
                sx={{
                  minWidth: 28,
                  width: 28,
                  height: 28,
                  p: 0,
                  fontSize: 14,
                  lineHeight: 1,
                  boxShadow: "none",
                }}
                customBorderColor="var(--aia-button-color)"
                customColor="var(--aia-button-color)"
                customHoverBackgroundColor="color-mix(in srgb, var(--aia-button-color) 6%, transparent)"
              >
                ✕
              </AiaButton>
            </AiaBox>
          </AiaBox>

          <AiaBox
            sx={{
              ml: 6.5,
              borderLeft: "1px solid #e2e8f0",
              pl: 3,
              mt: 1.25,
              display: "flex",
              flexDirection: "column",
              gap: 1.25,
            }}
          >
            {node.children.map((child, idx) =>
              renderNode(child, `${prefix}.${idx + 1}`)
            )}
          </AiaBox>
        </AiaBox>
      );
    }

    return (
      <AiaBox
        key={node.id}
        sx={{
          display: "flex",
          alignItems: "center",
          gap: 1.25,
          width: "100%",
          minHeight: 40,
          borderRadius: 1,
          "&:hover .filter-row-actions, &:focus-within .filter-row-actions": {
            opacity: 1,
            pointerEvents: "auto",
          },
        }}
      >
        <AiaBox sx={{ width: 52, textAlign: "center", color: "#64748b", fontSize: 12, fontWeight: 500 }}>
          {prefix}
        </AiaBox>

        <AiaBox
          sx={{
            flex: "0 1 auto",
            maxWidth: cw.fieldSelectMaxPx,
            width: "100%",
            minWidth: 0,
          }}
        >
          <AiaAutocomplete
            hideLabel
            freeSolo
            options={allFields}
            groupBy={(option) => option.group ?? ""}
            value={node.field}
            placeholder="Search field…"
            onChange={(val) => handleUpdateCondition(node.id, { field: toFieldValue(val) })}
            fullWidth
            sx={{ maxWidth: "100%", ...fieldAutocompleteSx }}
          />
        </AiaBox>

        <AiaBox sx={{ width: cw.operatorWidthPx, flexShrink: 0 }}>
          <AiaSelect
            options={[
              { label: "=", value: "=" },
              { label: "≠", value: "!=" },
              { label: ">", value: ">" },
              { label: "<", value: "<" },
              { label: "≥", value: ">=" },
              { label: "≤", value: "<=" },
              { label: "LIKE", value: "LIKE" },
              { label: "ILIKE", value: "ILIKE" },
              { label: "IN", value: "IN" },
              { label: "NOT IN", value: "NOT IN" },
              { label: "BETWEEN", value: "BETWEEN" },
              { label: "NOT BETWEEN", value: "NOT BETWEEN" },
              { label: "IS NULL", value: "IS NULL" },
              { label: "IS NOT NULL", value: "IS NOT NULL" },
            ]}
            value={node.operator}
            placeholder="="
            onChange={(val) => handleUpdateCondition(node.id, { operator: String(val) })}
            fullWidth
            sx={{ width: "100%", ...selectDensitySx }}
          />
        </AiaBox>

        {!["IS NULL", "IS NOT NULL"].includes(node.operator.toUpperCase()) ? (
          <>
            <AiaBox sx={{ width: 92, flexShrink: 0 }}>
              <AiaSelect
                options={[
                  { label: "Value", value: "literal" },
                  { label: "Column", value: "field" },
                ]}
                value={node.valueMode ?? "literal"}
                onChange={(val) =>
                  handleUpdateCondition(node.id, {
                    valueMode: val as "literal" | "field",
                    valueField:
                      val === "field" ? node.valueField ?? allFields[0]?.value ?? "" : "",
                  })
                }
                fullWidth
                sx={{ width: "100%", ...selectDensitySx }}
              />
            </AiaBox>

            <AiaBox
          sx={{
            width: "100%",
            maxWidth: cw.valueMaxPx,
            flexShrink: 0,
          }}
        >
              {node.valueMode === "field" ? (
                <AiaAutocomplete
                  hideLabel
                  freeSolo
                  options={allFields}
                  groupBy={(option) => option.group ?? ""}
                  value={node.valueField ?? ""}
                  placeholder="Search column…"
                  onChange={(val) =>
                    handleUpdateCondition(node.id, { valueField: toFieldValue(val) })
                  }
                  fullWidth
                  sx={{ maxWidth: "100%", ...fieldAutocompleteSx }}
                />
              ) : (
                <AiaInput
            value={node.value}
                  placeholder={["IN", "NOT IN"].includes(node.operator.toUpperCase()) ? "v1, v2, v3" : "value"}
            onChange={(val) => handleUpdateCondition(node.id, { value: val })}
            fullWidth
            sx={inputDensitySx}
          />
              )}
            </AiaBox>

            {["BETWEEN", "NOT BETWEEN"].includes(node.operator.toUpperCase()) ? (
              <>
                <AiaText sx={{ fontSize: 12, color: "#64748b", flexShrink: 0 }}>
                  and
                </AiaText>
                <AiaBox sx={{ width: 92, flexShrink: 0 }}>
                  <AiaSelect
                    options={[
                      { label: "Value", value: "literal" },
                      { label: "Column", value: "field" },
                    ]}
                    value={node.secondaryValueMode ?? "literal"}
                    onChange={(val) =>
                      handleUpdateCondition(node.id, {
                        secondaryValueMode: val as "literal" | "field",
                        secondaryValueField:
                          val === "field" ? node.secondaryValueField ?? allFields[0]?.value ?? "" : "",
                      })
                    }
                    fullWidth
                    sx={{ width: "100%", ...selectDensitySx }}
                  />
                </AiaBox>
                <AiaBox
                  sx={{
                    width: "100%",
                    maxWidth: cw.valueMaxPx,
                    flexShrink: 0,
                  }}
                >
                  {node.secondaryValueMode === "field" ? (
                    <AiaAutocomplete
                      hideLabel
                      freeSolo
                      options={allFields}
                      groupBy={(option) => option.group ?? ""}
                      value={node.secondaryValueField ?? ""}
                      placeholder="Search column…"
                      onChange={(val) =>
                        handleUpdateCondition(node.id, {
                          secondaryValueField: toFieldValue(val),
                        })
                      }
                      fullWidth
                      sx={{ maxWidth: "100%", ...fieldAutocompleteSx }}
                    />
                  ) : (
                    <AiaInput
                      value={node.secondaryValue ?? ""}
                      placeholder="second value"
                      onChange={(val) => handleUpdateCondition(node.id, { secondaryValue: val })}
                      fullWidth
                      sx={inputDensitySx}
                    />
                  )}
                </AiaBox>
              </>
            ) : null}
          </>
        ) : null}

        <AiaBox
          className="filter-row-actions"
          sx={{
            display: "flex",
            alignItems: "center",
            gap: 0.75,
            flexShrink: 0,
            ml: "auto",
            opacity: 0,
            pointerEvents: "none",
            transition: "opacity 0.18s ease",
          }}
        >
          <AiaButton
            variant="outlined"
            size="small"
            onClick={() => handleDelete(node.id)}
            sx={{
              minWidth: 28,
              width: 28,
              height: 28,
              p: 0,
              fontSize: 14,
              lineHeight: 1,
              boxShadow: "none",
            }}
            customBorderColor="var(--aia-button-color)"
            customColor="var(--aia-button-color)"
            customHoverBackgroundColor="color-mix(in srgb, var(--aia-button-color) 6%, transparent)"
          >
            ✕
          </AiaButton>
        </AiaBox>
      </AiaBox>
    );
  };

  const fullSql = rootGroups.map((g) => generateSQL(g, 0)).filter((part) => part.trim() !== "").join("\n\nAND\n\n");
  const selectedPreviewSql = previewMode === "expanded" && expandedPreviewSql
    ? expandedPreviewSql
    : previewSql;
  let resolvedPreviewSql = appendPreviewClauses(selectedPreviewSql ?? "", {
    whereSql: fullSql || preservedClauses?.whereSql,
    groupBySql: groupBySql || preservedClauses?.groupBySql,
    orderBySql: orderBySql || preservedClauses?.orderBySql,
    modifiers: preservedClauses?.modifiers,
  });
  for (const [reference, alias] of Object.entries(expandedReferenceReplacements ?? {})) {
    resolvedPreviewSql = resolvedPreviewSql.split(reference).join(alias);
  }
  resolvedPreviewSql = readablePreviewSql(resolvedPreviewSql, previewRelations ?? []);
  const previewOverride = previewOverrides[previewMode];
  const overrideRevision = JSON.stringify([previewRevision, sourceStructureSignature]);
  const hasPreviewOverride = previewOverride?.revision === overrideRevision;
  const editablePreviewSql = hasPreviewOverride ? previewOverride.sql : resolvedPreviewSql;
  const hasPreviewChanges = hasPreviewOverride && editablePreviewSql !== resolvedPreviewSql;
  const requiresProjectValues = useMemo(() => referencedSqlProjectValues(editablePreviewSql).length > 0, [editablePreviewSql]);
  const previewGateKey = JSON.stringify([editablePreviewSql, previewRevision, sourceValidationSignature]);
  const validationRevision = JSON.stringify([activeSttmId, editablePreviewSql, overrideRevision,
    requiresProjectValues ? resolveProjectValuePlaceholders(editablePreviewSql, projectAttributes) : null]);
  useLayoutEffect(() => {
    latestValidationRevision.current = validationRevision;
    latestReceipt.current = {contextSignature: sourceValidationSignature, previewKey: previewGateKey};
  }, [validationRevision, sourceValidationSignature, previewGateKey]);
  useEffect(() => {
    if (!requireSyncForNext) return;
    if (syncApplied && syncApplied === sourceValidationSignature) {
      setValidatedGateKey(previewGateKey);
      setSourcePreviewGate({validated:true,synced:true,contextSignature:sourceValidationSignature,previewKey:previewGateKey,persist:true});
      setSyncApplied(false);
      return;
    }
    if (isSyncingPreview || (requiresProjectValues && isLoadingProjectAttributes)) return;
    const restored = (!requiresProjectValues || !projectAttributesError) && !hasPreviewChanges && sourceValidation?.contextSignature === sourceValidationSignature && sourceValidation.valid && sourceValidation.synced;
    if (restored) {
      setValidatedGateKey(previewGateKey);
      setSourcePreviewGate({validated:true,synced:true,contextSignature:sourceValidationSignature});
    } else if (validatedGateKey !== previewGateKey || !hasPreviewChanges) {
      setSourcePreviewGate({validated:false,synced:false,contextSignature:sourceValidationSignature});
    }
  }, [previewGateKey, requireSyncForNext, setSourcePreviewGate, validatedGateKey, isSyncingPreview, syncApplied, sourceValidationSignature, sourceValidation, hasPreviewChanges, requiresProjectValues, isLoadingProjectAttributes, projectAttributesError]);

  const autoPreviewHeight = useMemo(() => {
    const lineCount = editablePreviewSql ? editablePreviewSql.split("\n").length : 1;
    const contentHeight =
      lineCount * SOURCE_QUERY_PREVIEW_LINE_HEIGHT + SOURCE_QUERY_PREVIEW_CHROME_HEIGHT;
    return Math.min(
      SOURCE_QUERY_PREVIEW_MAX_AUTO_HEIGHT,
      Math.max(SOURCE_QUERY_PREVIEW_MIN_HEIGHT, contentHeight),
    );
  }, [editablePreviewSql]);

  const previewHeight = Math.max(
    SOURCE_QUERY_PREVIEW_MIN_HEIGHT,
    autoPreviewHeight + previewHeightDelta,
  );
  // On its own tab the query or data fills the screen and scrolls inside, so there is no height handle.
  const fillsTab = visibleSection === "query" || visibleSection === "data";

  const handlePreviewResizeMouseDown = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      event.preventDefault();
      const startY = event.clientY;
      const startDelta = previewHeightDelta;
      const minDelta = SOURCE_QUERY_PREVIEW_MIN_HEIGHT - autoPreviewHeight;

      const handleMouseMove = (moveEvent: MouseEvent) => {
        setPreviewHeightDelta(
          Math.max(minDelta, startDelta + (moveEvent.clientY - startY)),
        );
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
    [autoPreviewHeight, previewHeightDelta],
  );

  const handleFilterBodyResizeMouseDown = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      event.preventDefault();
      const startY = event.clientY;
      const startHeight = filterBodyRef.current?.offsetHeight ?? FILTER_BODY_MIN_HEIGHT;

      const handleMouseMove = (moveEvent: MouseEvent) => {
        setFilterBodyHeight(
          Math.max(FILTER_BODY_MIN_HEIGHT, startHeight + (moveEvent.clientY - startY)),
        );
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
    [],
  );

  const handlePreviewSqlChange = (nextSql: string) => {
    previewEditRevision.current += 1;
    if (requireSyncForNext) setSourcePreviewGate({validated:false,synced:false});
    setPreviewOverrides((current) => ({ ...current, [previewMode]: { sql: nextSql, revision: overrideRevision } }));
    setSyncApplied(false);
    setValidatedGateKey(null);
    setPreviewValidation(null);
    setValidatedPreview(null);
  };

  useEffect(() => {
    if (!onApplySql) return;
    const reviewAgentSql = (event: Event) => {
      const { sttmId, sql, result } = (event as CustomEvent).detail;
      if (result.accepted || !activeSttmId || sttmId !== activeSttmId || hasPreviewChanges) return;
      previewEditRevision.current += 1;
      setPreviewMode("runtime");
      if (requireSyncForNext) setSourcePreviewGate({validated:false,synced:false});
      setPreviewOverrides(current => ({ ...current, runtime: {sql, revision: overrideRevision} }));
      setSyncApplied(false);
      setValidatedGateKey(null);
      setPreviewValidation(null);
      setValidatedPreview(null);
      onOpenQueryPreview?.();
      result.accepted = true;
    };
    window.addEventListener("sttm:review-agent-sql", reviewAgentSql);
    return () => window.removeEventListener("sttm:review-agent-sql", reviewAgentSql);
  }, [activeSttmId, hasPreviewChanges, onApplySql, onOpenQueryPreview, overrideRevision, requireSyncForNext, setSourcePreviewGate]);

  const handleResetPreviewSql = () => {
    previewEditRevision.current += 1;
    if (requireSyncForNext) setSourcePreviewGate({validated:false,synced:false});
    setPreviewOverrides((current) => {
      const next = { ...current };
      delete next[previewMode];
      return next;
    });
    setPreviewValidation(null);
    setValidatedPreview(null);
    setValidatedGateKey(null);
    setSyncApplied(false);
  };

  const handleValidatePreviewSql = async (): Promise<boolean> => {
    const revision = validationRevision;
    const sequence = ++validationSequence.current;
    const current = () => sequence === validationSequence.current && latestValidationRevision.current === revision;
    if (requiresProjectValues) {
      if (isLoadingProjectAttributes) return false;
      if (projectAttributesError) {
        setPreviewValidation({type: "error", message: "Could not load project Values. Reload Values to validate this query."});
        return false;
      }
    }
    const validationSql = requiresProjectValues
      ? resolveProjectValuePlaceholders(editablePreviewSql, projectAttributes)
      : editablePreviewSql;
    const unresolvedValues = requiresProjectValues ? referencedSqlProjectValues(validationSql) : [];
    if (unresolvedValues.length) {
      setPreviewValidation({type: "error", message: `Add or correct these project Values before validating: ${unresolvedValues.join(", ")}.`});
      return false;
    }
    setValidatedGateKey(null);
    if (requireSyncForNext) setSourcePreviewGate({ validated: false, synced: false });
    if (!editablePreviewSql.trim()) {
      setPreviewValidation({ type: "error", message: "Enter SQL before validating the query." });
      return false;
    }
    if (/\b(?:CTE|DERIVED)\.(?:CTE|DERIVED)\./i.test(editablePreviewSql) ||
        /^\s*-- Derived source .* needs SQL or a physical view/m.test(editablePreviewSql)) {
      setPreviewValidation({
        type: "error",
        message: "A selected derived source has no executable SQL or physical view. Complete that source before validation.",
      });
      return false;
    }

    const tableById = new Map(effectiveSqlCatalog.map((table) => [table.id, table]));
    const toTableRef = (table: TableMeta | undefined) => ({
      database: table?.database ?? "",
      schema: table?.schema ?? "",
      table: table?.name ?? "",
    });
    const isSyntheticDerived = (table: TableMeta) =>
      table.tag === "CTE" ||
      table.tag === "Derived" ||
      ["CTE", "DERIVED"].includes((table.database ?? "").toUpperCase());
    const sourceTables = effectiveSqlCatalog
      .filter((table) => !isSyntheticDerived(table))
      .map((table) => toTableRef(table))
      .filter((table) => table.database && table.schema && table.table);
    const drivingTableMeta = drivingTableId ? tableById.get(drivingTableId) : undefined;
    const drivingTable = toTableRef(
      drivingTableMeta && !isSyntheticDerived(drivingTableMeta) ? drivingTableMeta : undefined,
    );

    try {
      setIsValidatingPreview(true);
      setPreviewValidation(null);
      setValidatedPreview(null);
      const result = await dbService.validateDerivedSource({
        derived_source_name: "__selection_query_validation__",
        sql_text: validationSql,
        source_tables: sourceTables,
        driving_table: drivingTable.database && drivingTable.schema && drivingTable.table
          ? drivingTable
          : null,
        relationships: relationships
          .map((relationship) => ({
            id: relationship.id,
            left_table: toTableRef(tableById.get(relationship.leftTableId)),
            right_table: toTableRef(tableById.get(relationship.rightTableId)),
            join_type: relationship.joinType ?? "INNER",
            constraint_name: relationship.constraintName ?? null,
            source: relationship.source ?? "USER_DEFINED",
            locked: relationship.locked ?? false,
            conditions: (relationship.conditions ?? [])
              .filter((condition) => condition.leftColumn && condition.rightColumn)
              .map((condition) => ({
                left_column: condition.leftColumn as string,
                right_column: condition.rightColumn as string,
                operator: condition.operator ?? "=",
                ...joinConnectorPayload(condition.connector),
              })),
          }))
          .filter(
            (relationship) =>
              !["CTE", "DERIVED"].includes(relationship.left_table.database.toUpperCase()) &&
              !["CTE", "DERIVED"].includes(relationship.right_table.database.toUpperCase()) &&
              relationship.left_table.database &&
              relationship.left_table.schema &&
              relationship.left_table.table &&
              relationship.right_table.database &&
              relationship.right_table.schema &&
              relationship.right_table.table,
          ),
        filters: rootGroups,
      });
      if (!current()) return false;
      if (!result.valid) {
        if (requireSyncForNext) setSourcePreviewGate({validated:false,synced:false,...latestReceipt.current,persist:true});
        setPreviewValidation({
          type: "error",
          message: result.message || "Snowflake did not accept the query.",
        });
        return false;
      }
      const rowCount = result.preview_rows?.length ?? 0;
      setValidatedPreview({
        columns: (result.preview_columns ?? []).map((column) => ({
          name: column.name,
          dataType: column.data_type,
        })),
        rows: (result.preview_rows ?? []).map((row) => row.values),
      });
      setPreviewValidation({
        type: "success",
        message: result.message || `SQL is valid. The preview query returned ${rowCount} sample row${rowCount === 1 ? "" : "s"}.`,
      });
      setValidatedGateKey(latestReceipt.current.previewKey);
      // Generated and imported SQL already represent the visual workspace.
      // Only a distinct SQL-editor override needs an explicit Sync Up.
      if (requireSyncForNext) setSourcePreviewGate({ validated: true, synced: !hasPreviewChanges, ...latestReceipt.current,persist:true });
      return true;
    } catch (error) {
      if (!current()) return false;
      if (requireSyncForNext) setSourcePreviewGate({validated:false,synced:false,...latestReceipt.current,persist:true});
      setPreviewValidation({
        type: "error",
        message: getApiErrorMessage(error, "Unable to validate the query in Snowflake."),
      });
      return false;
    } finally {
      if (sequence === validationSequence.current) setIsValidatingPreview(false);
    }
  };

  const handleSyncPreviewSql = async () => {
    if (validatedGateKey !== previewGateKey || !onApplySql) {
      setPreviewValidation({ type: "error", message: "Validate this SQL before syncing it to the visual builder." });
      return;
    }
    const submittedEditRevision = previewEditRevision.current;
    try {
      setIsSyncingPreview(true);
      const syncResult = await onApplySql(editablePreviewSql);
      if (previewEditRevision.current !== submittedEditRevision) {
        setValidatedGateKey(null);
        setSyncApplied(false);
        if (requireSyncForNext) setSourcePreviewGate({ validated: false, synced: false });
        setPreviewValidation({ type: "error", message: "SQL changed during Sync Up. The newer text is still in the editor; validate and sync it before continuing." });
        return;
      }
      setPreviewOverrides((current) => {
        const next = { ...current };
        delete next[previewMode];
        return next;
      });
      setPreviewValidation({ type: "success", message: syncResult?.message ?? "Validated SQL is synchronized to the visual builder." });
      if (requireSyncForNext && syncResult?.validationContext) setSyncApplied(syncResult.validationContext);
    } catch (error) {
      setPreviewValidation({ type: "error", message: getApiErrorMessage(error, "The SQL could not be mapped to the visual builder.") });
    } finally {
      setIsSyncingPreview(false);
    }
  };

  const rootCount = rootGroups.length;
  const rootBadgeLabel =
    rootCount === 1 ? "1 root group" : `${rootCount} root groups`;
  const groupingBadgeLabel =
    groupByItems.length === 1 ? "1 grouping" : `${groupByItems.length} groupings`;
  const sortingBadgeLabel =
    orderByItems.length === 1 ? "1 sort" : `${orderByItems.length} sorts`;

  const tabButtonSx = (active: boolean): React.CSSProperties => ({
    border: "none",
    background: active ? "#eff6ff" : "transparent",
    color: active ? "#1d4ed8" : "#64748b",
    borderRadius: 999,
    padding: "6px 12px",
    fontSize: 12,
    fontWeight: 700,
    cursor: "pointer",
  });

  return (
    <AiaBox
      style={visibleSection === "lineage" ? HIDDEN_SECTION_STYLE : undefined}
      sx={{ display: "flex", flexDirection: "column", gap: 1.5, ...(fillsTab ? { flex: 1, minHeight: 0 } : { flexShrink: 0 }) }}
    >
    <AiaBox
      className="filter-section"
      style={showBuilderSection ? undefined : HIDDEN_SECTION_STYLE}
      sx={{
        backgroundColor: "#ffffff",
        display: "flex",
        flexDirection: "column",
        pb: 0,
      }}
    >
      <AiaBox
        className="filter-header"
        sx={{
          px: 3,
          minHeight: "var(--aia-workspace-section-header-min-height)",
          borderBottom: "1px solid #e5e7eb",
          flexShrink: 0,
          gap: 2,
          overflow: "visible",
        }}
      >
        <AiaBox
          sx={{
            display: "flex",
            alignItems: "center",
            gap: 1.25,
            flexWrap: "wrap",
            flex: 1,
            minWidth: 0,
            overflow: "visible",
          }}
        >
          <FilterListRoundedIcon
            sx={{
              fontSize: "calc(var(--aia-card-title-font-size) + 2px)",
              color: "var(--aia-card-title-color)",
              flexShrink: 0,
            }}
            aria-hidden
          />
          <AiaText
            sx={{
              ...textStyleCssVars("cardTitle"),
              textTransform: "capitalize",
              letterSpacing: "-0.01em",
              ...titleSx,
            }}
          >
            Filter conditions
          </AiaText>
          <AiaText sx={{ fontSize: 12, color: "#64748b" }}>
            Query builder
          </AiaText>
          <AiaChip
            size="small"
            color="primary"
            label={
              activeTab === "filters"
                ? rootBadgeLabel
                : activeTab === "grouping"
                  ? groupingBadgeLabel
                  : sortingBadgeLabel
            }
          />
          <AiaBox data-tour={TOUR_TARGETS.sttmFilterTabs} sx={{ display: "flex", alignItems: "center", gap: 1 }}>
        <button
          type="button"
              style={tabButtonSx(activeTab === "filters")}
              onClick={() => setActiveTab("filters")}
        >
              Filters
        </button>
            <button
              type="button"
              style={tabButtonSx(activeTab === "grouping")}
              onClick={() => setActiveTab("grouping")}
            >
              Grouping
            </button>
            <button
              type="button"
              style={tabButtonSx(activeTab === "sorting")}
              onClick={() => setActiveTab("sorting")}
            >
              Sorting
            </button>
          </AiaBox>
        </AiaBox>
        <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1, flexShrink: 0 }}>
          <AiaButton
            data-tour={TOUR_TARGETS.sttmAddGroup}
            size="small"
            variant="outlined"
            startIcon={<AddIcon sx={{ fontSize: 18 }} />}
            onClick={
              activeTab === "filters"
                ? handleAddRootGroup
                : activeTab === "grouping"
                  ? handleAddGroupBy
                  : handleAddOrderBy
            }
            disabled={tables.length === 0}
            sx={{ minWidth: 0, boxShadow: "none", flexShrink: 0 }}
            customBorderColor="var(--aia-state-success-color)"
            customColor="var(--aia-state-success-color)"
            customHoverBackgroundColor="var(--aia-state-success-hover-bg)"
          >
            {activeTab === "filters"
              ? "Add Group"
              : activeTab === "grouping"
                ? "Add Grouping"
                : "Add Sort"}
          </AiaButton>
          <AiaIconButton
            size="small"
            onClick={() => setIsFiltersExpanded((expanded) => !expanded)}
            aria-expanded={isFiltersExpanded}
            aria-label={
              isFiltersExpanded ? "Collapse filter conditions" : "Expand filter conditions"
            }
          >
            {isFiltersExpanded ? (
              <KeyboardArrowDownRoundedIcon sx={{ fontSize: 20, color: "#6b7280" }} />
            ) : (
              <KeyboardArrowRightRoundedIcon sx={{ fontSize: 20, color: "#6b7280" }} />
            )}
          </AiaIconButton>
        </AiaBox>
      </AiaBox>

    
      <AiaBox
        ref={filterBodyRef}
        className="filter-body"
        sx={{
          px: 3,
          pb: 3,
          flexDirection: "column",
          boxSizing: "border-box",
        }}
        style={{
          display: isFiltersExpanded ? "flex" : "none",
          ...(filterBodyHeight === null
            ? { minHeight: FILTER_BODY_DEFAULT_MIN_HEIGHT }
            : { flex: "0 0 auto", height: filterBodyHeight }),
        }}
      >
        {tables.length === 0 ? (
          <div className="filter-empty-state" aria-hidden>
            <div className="canvas-area__empty-inner">
              Select one or more tables from Source selection. They will appear
              here so you can define filter conditions.
            </div>
          </div>
        ) : activeTab === "filters" ? (
          <>
            <AiaBox
          sx={{
            display: "flex",
            alignItems: "center",
            py: 1.25,
            borderBottom: "1px solid #f1f5f9",
            color: "#94a3b8",
            fontSize: 10,
            fontWeight: 800,
            letterSpacing: "0.08em",
          }}
        >
              <AiaBox sx={{ width: 52, textAlign: "center" }}>#</AiaBox>
              <AiaBox sx={{ flex: 1 }}>CONDITION / GROUP</AiaBox>
            </AiaBox>

            <AiaBox sx={{ mt: 2, display: "flex", flexDirection: "column", gap: 1.25 }}>
          {rootGroups.map((group, idx) => renderNode(group, `${idx + 1}`))}
            </AiaBox>
          </>
        ) : activeTab === "grouping" ? (
          <AiaBox sx={{ mt: 2, display: "flex", flexDirection: "column", gap: 1.25 }}>
            <AiaBox
              sx={{
                display: "grid",
                gridTemplateColumns: "52px minmax(0, 320px) auto",
                gap: 1.25,
                alignItems: "center",
                py: 1.25,
                borderBottom: "1px solid #f1f5f9",
                color: "#94a3b8",
                fontSize: 10,
                fontWeight: 800,
                letterSpacing: "0.08em",
              }}
            >
              <AiaBox sx={{ textAlign: "center" }}>#</AiaBox>
              <AiaBox>GROUP BY FIELD</AiaBox>
              <AiaBox />
            </AiaBox>
            {groupByItems.map((item, idx) => (
              <AiaBox
                key={item.id}
                sx={{
                  display: "grid",
                  gridTemplateColumns: "52px minmax(0, 320px) auto",
                  gap: 1.25,
                  alignItems: "center",
                  minHeight: 40,
                }}
              >
                <AiaBox sx={{ textAlign: "center", color: "#64748b", fontSize: 12, fontWeight: 500 }}>
                  {idx + 1}
                </AiaBox>
                <AiaAutocomplete
                  hideLabel
                  freeSolo
                  options={allFields}
                  groupBy={(option) => option.group ?? ""}
                  value={item.field}
                  placeholder="Search field…"
                  onChange={(val) => handleUpdateGroupBy(item.id, toFieldValue(val))}
                  fullWidth
                  sx={{ maxWidth: 320, ...fieldAutocompleteSx }}
                />
                <AiaButton
                  variant="text"
                  size="small"
                  rounded="full"
                  onClick={() => handleDeleteGroupBy(item.id)}
                  customColor="#ef4444"
                >
                  ✕
                </AiaButton>
              </AiaBox>
            ))}
          </AiaBox>
        ) : (
          <AiaBox sx={{ mt: 2, display: "flex", flexDirection: "column", gap: 1.25 }}>
            <AiaBox
              sx={{
                display: "grid",
                gridTemplateColumns: "52px minmax(0, 320px) 120px auto",
                gap: 1.25,
                alignItems: "center",
                py: 1.25,
                borderBottom: "1px solid #f1f5f9",
                color: "#94a3b8",
                fontSize: 10,
                fontWeight: 800,
                letterSpacing: "0.08em",
              }}
            >
              <AiaBox sx={{ textAlign: "center" }}>#</AiaBox>
              <AiaBox>SORT FIELD</AiaBox>
              <AiaBox>DIRECTION</AiaBox>
              <AiaBox />
            </AiaBox>
            {orderByItems.map((item, idx) => (
              <AiaBox
                key={item.id}
                sx={{
                  display: "grid",
                  gridTemplateColumns: "52px minmax(0, 320px) 120px auto",
                  gap: 1.25,
                  alignItems: "center",
                  minHeight: 40,
                }}
              >
                <AiaBox sx={{ textAlign: "center", color: "#64748b", fontSize: 12, fontWeight: 500 }}>
                  {idx + 1}
                </AiaBox>
                <AiaAutocomplete
                  hideLabel
                  freeSolo
                  options={allFields}
                  groupBy={(option) => option.group ?? ""}
                  value={item.field}
                  placeholder="Search field…"
                  onChange={(val) =>
                    handleUpdateOrderBy(item.id, { field: toFieldValue(val) })
                  }
                  fullWidth
                  sx={{ maxWidth: 320, ...fieldAutocompleteSx }}
                />
                <AiaSelect
                  options={[
                    { label: "Ascending", value: "ASC" },
                    { label: "Descending", value: "DESC" },
                  ]}
                  value={item.direction}
                  onChange={(val) => handleUpdateOrderBy(item.id, { direction: val as SortDirection })}
                  fullWidth
                  sx={{ width: 120, ...selectDensitySx }}
                />
                <AiaButton
                  variant="text"
                  size="small"
                  rounded="full"
                  onClick={() => handleDeleteOrderBy(item.id)}
                  customColor="#ef4444"
                >
                  ✕
                </AiaButton>
              </AiaBox>
            ))}
          </AiaBox>
        )}
      </AiaBox>

      {isFiltersExpanded ? (
        <AiaResizeHandle
          className="canvas-area__resize-handle"
          direction="vertical"
          onMouseDown={handleFilterBodyResizeMouseDown}
        />
      ) : null}
    </AiaBox>

      {showPreview && tables.length > 0 && (
        <AiaBox
          className="filter-preview"
          data-tour={previewTourTarget ?? TOUR_TARGETS.sttmQueryPreview}
          style={!showQuerySection
            ? HIDDEN_SECTION_STYLE
            // On its own tab the editor runs edge to edge, like the Mapping screen's SQL tab.
            : fillsTab ? { flex: "1 1 auto", minHeight: 0, border: "none", borderRadius: 0 } : undefined}
        >
          <SqlEditor
            className="filter-preview__sql-editor"
            value={editablePreviewSql}
            onChange={handlePreviewSqlChange}
            completionCandidates={sqlCompletionCandidates}
            title={previewMode === "expanded" ? `${previewLabel} · DERIVED SOURCES EXPANDED` : previewLabel}
            toolbarActions={(
              <>
                {expandedPreviewSql ? (
                  <AiaBox data-tour={TOUR_TARGETS.sttmSqlViewToggle} sx={{ display: "inline-flex", alignItems: "center", gap: 1 }}>
                    <AiaButton
                      size="small"
                      variant={previewMode === "runtime" ? "contained" : "outlined"}
                      onClick={() => { previewEditRevision.current += 1; setPreviewMode("runtime"); }}
                      sx={{ minHeight: 28, py: 0.25, whiteSpace: "nowrap" }}
                    >
                      Runtime view
                    </AiaButton>
                    <AiaButton
                      size="small"
                      variant={previewMode === "expanded" ? "contained" : "outlined"}
                      onClick={() => { previewEditRevision.current += 1; setPreviewMode("expanded"); }}
                      sx={{ minHeight: 28, py: 0.25, whiteSpace: "nowrap" }}
                    >
                      Expanded SQL
                    </AiaButton>
                  </AiaBox>
                ) : null}
                {hasPreviewOverride ? (
                  <AiaButton
                    data-tour={TOUR_TARGETS.sttmSqlReset}
                    size="small"
                    variant="text"
                    onClick={handleResetPreviewSql}
                    sx={{ minHeight: 28, py: 0.25, whiteSpace: "nowrap" }}
                  >
                    Reset
                  </AiaButton>
                ) : null}
                <AiaButton
                  data-tour={TOUR_TARGETS.sttmSqlValidateRun}
                  size="small"
                  variant="outlined"
                  disabled={isValidatingPreview || isSyncingPreview || (requiresProjectValues && isLoadingProjectAttributes)}
                  onClick={() => {
                    if (requiresProjectValues && projectAttributesError) {
                      setPreviewValidation(null);
                      void reloadProjectAttributes();
                      return;
                    }
                    void handleValidatePreviewSql().then((valid) => {
                      if (valid) onPreviewRun?.();
                    });
                  }}
                  sx={{ minHeight: 28, py: 0.25, whiteSpace: "nowrap" }}
                >
                  {isValidatingPreview ? "Validating…" : requiresProjectValues && isLoadingProjectAttributes ? "Loading Values…"
                    : requiresProjectValues && projectAttributesError ? "Reload Values" : "Validate & Run"}
                </AiaButton>
                {onApplySql ? <AiaButton data-tour={TOUR_TARGETS.sttmSqlSyncUp} size="small" variant="outlined"
                  disabled={isValidatingPreview || isSyncingPreview || validatedGateKey !== previewGateKey || !hasPreviewChanges}
                  onClick={() => void handleSyncPreviewSql()}
                  sx={{ minHeight: 28, py: 0.25, whiteSpace: "nowrap" }}>
                  {isSyncingPreview ? "Syncing…" : hasPreviewChanges ? "Sync Up" : "Already in sync"}
                </AiaButton> : null}
              </>
            )}
            emptyText="-- No query clauses defined"
            showCopy
            copyTourTarget={TOUR_TARGETS.sttmSqlCopy}
            fillHeight={fillsTab}
            minHeight={fillsTab ? SOURCE_QUERY_PREVIEW_MIN_HEIGHT : previewHeight}
            maxHeight={fillsTab ? undefined : previewHeight}
            sx={{
              width: "100%",
              border: "none",
              borderRadius: 0,
              ...(fillsTab ? { flex: 1 } : null),
            }}
          />
          {fillsTab ? null : (
            <AiaResizeHandle
              className="canvas-area__resize-handle"
              direction="vertical"
              onMouseDown={handlePreviewResizeMouseDown}
            />
          )}
          {previewValidation ? (
            <AiaBox
              role={previewValidation.type === "error" ? "alert" : "status"}
              sx={{
                px: 1.5,
                py: 1,
                borderTop: "1px solid",
                borderColor: previewValidation.type === "success" ? "#bbf7d0" : "#fecaca",
                backgroundColor: previewValidation.type === "success" ? "#f0fdf4" : "#fef2f2",
              }}
            >
              <AiaText sx={{ fontSize: 12, color: previewValidation.type === "success" ? "#166534" : "#b91c1c" }}>
                {previewValidation.message}
              </AiaText>
            </AiaBox>
          ) : null}
          {/* Select Tables shows the rows on its Data Preview tab instead. */}
          {validatedPreview && visibleSection === "all" ? (
            <AiaBox sx={{ borderTop: "1px solid #e2e8f0", backgroundColor: "#ffffff" }}>
              <AiaBox
                sx={{
                  display: "flex",
                  justifyContent: "space-between",
                  gap: 1,
                  px: 1.5,
                  py: 1,
                  borderBottom: "1px solid #e2e8f0",
                }}
              >
                <AiaText sx={{ fontSize: 12, fontWeight: 700, color: "#334155" }}>
                  Sample data
                </AiaText>
                <AiaText sx={{ fontSize: 11, color: "#64748b" }}>
                  {validatedPreview.columns.length} columns · {validatedPreview.rows.length} rows
                </AiaText>
              </AiaBox>
              {validatedPreview.columns.length ? (
                <AiaBox sx={{ width: "100%", maxHeight: 280, overflow: "auto" }}>
                  <table style={{ width: "max-content", minWidth: "100%", borderCollapse: "collapse" }}>
                    <thead>
                      <tr>
                        {validatedPreview.columns.map((column) => (
                          <th
                            key={column.name}
                            style={{
                              position: "sticky",
                              top: 0,
                              zIndex: 1,
                              padding: "8px 12px",
                              borderBottom: "1px solid #cbd5e1",
                              background: "#f8fafc",
                              color: "#334155",
                              fontSize: 11,
                              textAlign: "left",
                              whiteSpace: "nowrap",
                            }}
                          >
                            <div>{column.name}</div>
                            <div style={{ color: "#94a3b8", fontWeight: 400 }}>{column.dataType}</div>
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {validatedPreview.rows.map((row, rowIndex) => (
                        <tr key={rowIndex}>
                          {validatedPreview.columns.map((column) => (
                            <td
                              key={`${rowIndex}:${column.name}`}
                              style={{
                                maxWidth: 320,
                                padding: "8px 12px",
                                borderBottom: "1px solid #f1f5f9",
                                color: "#475569",
                                fontSize: 11,
                                whiteSpace: "normal",
                                overflowWrap: "anywhere",
                              }}
                            >
                              {row[column.name] == null
                                ? "NULL"
                                : typeof row[column.name] === "object"
                                  ? JSON.stringify(row[column.name])
                                  : String(row[column.name])}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </AiaBox>
              ) : (
                <AiaText sx={{ px: 1.5, py: 1.25, fontSize: 12, color: "#64748b" }}>
                  The query is valid but did not return a preview schema.
                </AiaText>
              )}
            </AiaBox>
          ) : null}
        </AiaBox>
      )}
      {showPreview && visibleSection === "data" ? (
        <SelectTablesDataPreview
          hasTables={tables.length > 0}
          loading={isValidatingPreview}
          error={previewValidation?.type === "error" ? previewValidation.message : null}
          result={validatedPreview}
          onOpenQueryPreview={onOpenQueryPreview}
        />
      ) : null}
      {showPreview && tables.length === 0 && visibleSection === "query" ? (
        <AiaBox className="filter-preview">
          <AiaText sx={{ px: 1.5, py: 3, fontSize: 12, color: "#64748b", textAlign: "center" }}>
            Select source tables in the Select Tables tab to build a query.
          </AiaText>
        </AiaBox>
      ) : null}
    </AiaBox>
  );
}
