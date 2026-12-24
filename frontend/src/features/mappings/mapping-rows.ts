import type { STTMRecord } from "@/services/projectService";
import { timestampOf, type AllMappingListItem, type MappingPerson } from "./all-mappings-data";

/** The project fields a mapping row shows. */
type RowProject = { project_id: string; project_name: string };

function initialsFor(name?: string | null) {
  const value = (name || "AI Workbench").trim();
  const parts = value.split(/\s+/).filter(Boolean);
  return (parts.length > 1 ? `${parts[0][0]}${parts[1][0]}` : value.slice(0, 2)).toUpperCase();
}

function formatCreatedAt(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return `${date.toLocaleDateString("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  })} · ${date.toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  })}`;
}

function personFor(name: string, at?: string | null): MappingPerson {
  return { initials: initialsFor(name), name, timestamp: formatCreatedAt(at) };
}

function statusForSttm(record: STTMRecord) {
  // Checked first: a mapping published before still says COMPLETE while a new publish runs.
  if (record.publish_in_progress) {
    return "Publishing" as const;
  }
  const normalized = record.status?.toUpperCase();
  if (normalized === "COMPLETE" || normalized === "COMPLETED" || normalized === "PUBLISHED") {
    return "Complete" as const;
  }
  if (normalized === "DRAFT" && !record.mapped_count) {
    return "Draft" as const;
  }
  return "Partial" as const;
}

export function mappingItemFromSttm(
  record: STTMRecord,
  project: RowProject,
  index: number,
): AllMappingListItem {
  const metadata = record.metadata ?? {};
  const sourceSummary =
    typeof metadata.source_summary === "string" ? metadata.source_summary : null;
  const description =
    typeof record.description === "string" && record.description.trim()
      ? record.description
      : null;
  const createdByName =
    metadata.bootstrap_origin === "project_template" && typeof metadata.created_by_name === "string" && metadata.created_by_name.trim()
      ? metadata.created_by_name.trim()
      : typeof metadata.actor_user_id === "string" && metadata.actor_user_id.trim()
      ? metadata.actor_user_id
      : typeof metadata.created_by === "string" && metadata.created_by.trim()
        ? metadata.created_by
        : null;
  const creator = createdByName || record.created_by?.trim() || "AI Workbench";
  // Older backends do not send updated_by; the creator is then the best known writer.
  const modifier = record.updated_by?.trim() || creator;
  const target = record.target_table || "Target not selected";
  const mapped = `${record.mapped_count ?? 0}/${record.mapping_count ?? 0}`;

  return {
    id: record.sttm_id,
    index,
    name: record.sttm_name || target,
    qualifiedName: target,
    status: statusForSttm(record),
    projectId: project.project_id,
    projectName: project.project_name,
    aiSummary:
      sourceSummary ||
      description ||
      `STTM draft for ${target}. ${mapped} mapped row${record.mapping_count === 1 ? "" : "s"}; latest semantic bundle ${
        record.semantic_bundle_id ? "is linked" : "has not been linked yet"
      }.`,
    createdBy: personFor(creator, record.created_at),
    lastModifiedBy: personFor(modifier, record.updated_at ?? record.created_at),
    createdAtMs: timestampOf(record.created_at),
    lastActivityAt: timestampOf(record.updated_at ?? record.created_at),
    logicalTargetKey: typeof metadata.logical_target_table_key === "string" ? metadata.logical_target_table_key : undefined,
    sourceSystemKey: typeof metadata.source_system_key === "string" ? metadata.source_system_key : undefined,
  };
}
