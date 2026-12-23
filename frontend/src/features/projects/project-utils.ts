import type { ProjectColorOption } from "./project-color-options";
import type { ProjectItem, ProjectPerson } from "./projects-data";

function slugify(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

export function formatProjectTimestamp(date: Date): string {
  const day = date.getDate().toString().padStart(2, "0");
  const month = date.toLocaleString("en-GB", { month: "short" });
  const year = date.getFullYear();
  const hours = date.getHours().toString().padStart(2, "0");
  const minutes = date.getMinutes().toString().padStart(2, "0");

  return `${day} ${month} ${year} · ${hours}:${minutes}`;
}

export function buildProjectsSummary(items: ProjectItem[]) {
  return {
    projectCount: items.length,
    totalMappings: items.reduce((sum, project) => sum + project.totalMappings, 0),
    complete: items.reduce((sum, project) => sum + project.completeCount, 0),
    inProgress: items.reduce(
      (sum, project) => sum + project.partialCount + project.draftCount,
      0,
    ),
  };
}

export function createProjectItem(params: {
  name: string;
  description: string;
  color: ProjectColorOption;
  createdBy?: ProjectPerson;
  domain?: string;
  intendedOutcome?: string;
  businessProcess?: string;
  owner?: string;
  linkedProjectIds?: string[];
  projectTemplateId?: string;
  sourceSystemKey?: string;
  bootstrapMode?: "AUTO" | "EMPTY";
  bootstrapIdempotencyKey?: string;
  selectedTargetTables?: string[];
}): ProjectItem {
  const timestamp = formatProjectTimestamp(new Date());
  const person =
    params.createdBy ??
    ({
      initials: "SW",
      name: "Shane Watson",
      timestamp,
    } satisfies ProjectPerson);

  const trimmedName = params.name.trim();
  const trimmedDescription = params.description.trim();

  return {
    id: `${slugify(trimmedName) || "project"}-${Date.now()}`,
    name: trimmedName,
    // Saved as typed; an empty description shows a "No description" placeholder.
    description: trimmedDescription,
    themeColor: params.color.color,
    themeBg: params.color.bg,
    themeBorder: params.color.color,
    coveragePercent: 0,
    coverageBarColor: params.color.color,
    totalMappings: 0,
    completeCount: 0,
    partialCount: 0,
    draftCount: 0,
    firmValueCount: 0,
    sqlUploadCount: 0,
    createdBy: person,
    lastModifiedBy: person,
    domain: params.domain?.trim() || undefined,
    intendedOutcome: params.intendedOutcome?.trim() || undefined,
    businessProcess: params.businessProcess?.trim() || undefined,
    owner: params.owner?.trim() || undefined,
    linkedProjectIds: params.linkedProjectIds ?? [],
    projectTemplateId: params.projectTemplateId,
    sourceSystemKey: params.sourceSystemKey,
    bootstrapMode: params.bootstrapMode,
    bootstrapIdempotencyKey: params.bootstrapIdempotencyKey,
    selectedTargetTables: params.selectedTargetTables,
  };
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// The date as the server's search read it, e.g. "24 Nov 2026" (UTC).
function searchableDate(value?: string | null): string {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return "";
  return `${String(date.getUTCDate()).padStart(2, "0")} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()}`;
}

/**
 * True when any column of the projects table shows the search text, with the rules the
 * server used: text columns (name, description, created by and the dates) match on
 * contained text; a number ("33") matches the mapping, firm value, SQL upload or coverage
 * count, and "50%" matches coverage only.
 */
export function projectMatchesSearch(
  record: {
    project_name: string;
    description?: string | null;
    created_by?: string | null;
    created_at?: string | null;
    updated_at?: string | null;
    sttm_count: number;
    total_mappings: number;
    coverage_percent: number;
    sql_upload_count?: number;
  },
  firmValueCount: number,
  query: string,
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const description = (record.description ?? "").trim();
  const text = [
    record.project_name ?? "",
    /^no description yet\.?$/i.test(description) ? "" : description,
    record.created_by || "AI Workbench",
    searchableDate(record.created_at),
    searchableDate(record.updated_at || record.created_at),
  ]
    .join(" ")
    .toLowerCase();
  if (text.includes(q)) return true;
  const number = /^(\d+)\s*(%?)$/.exec(q);
  if (!number) return false;
  const value = Number(number[1]);
  const coverage = Math.round(record.coverage_percent || 0);
  if (number[2]) return coverage === value;
  return [record.total_mappings || record.sttm_count || 0, firmValueCount, record.sql_upload_count || 0, coverage].includes(value);
}
