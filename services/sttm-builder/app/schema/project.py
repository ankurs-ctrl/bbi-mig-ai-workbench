from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schema.common import TableRef
from app.schema.workspace_context import WorkbenchContextSnapshotV1


ProjectStatus = Literal["ACTIVE", "ARCHIVED"]
ProjectAttributeStatus = Literal["ACTIVE", "INACTIVE"]
ProjectBootstrapMode = Literal["AUTO", "EMPTY"]
STTMStatus = Literal[
    "DRAFT",
    "IMPORTING",
    "IMPORT_FAILED",
    "IN_PROGRESS",
    "COMPLETE",
    "SUPERSEDED",
]


class ProjectPrecedentLinkInput(BaseModel):
    precedent_project_id: str = Field(min_length=1)
    priority: int = Field(default=50, ge=0, le=100)
    knowledge_categories: list[str] = Field(default_factory=list)
    allow_project_specific_values: bool = False


class MappingPrecedentLinkInput(BaseModel):
    precedent_sttm_id: str = Field(min_length=1)
    priority: int = Field(default=75, ge=0, le=100)
    knowledge_categories: list[str] = Field(default_factory=list)
    target_compatibility: str | None = None
    mapping_lifecycle: str | None = None
    purpose: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    allow_project_specific_values: bool = False


class ProjectPrecedentLinkRecord(ProjectPrecedentLinkInput):
    project_link_id: str
    project_id: str
    status: str = "active"
    precedent_project_name: str | None = None
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class MappingPrecedentLinkRecord(MappingPrecedentLinkInput):
    mapping_link_id: str
    sttm_id: str
    status: str = "active"
    precedent_project_id: str | None = None
    precedent_sttm_name: str | None = None
    precedent_target_table: str | None = None
    precedent_status: str | None = None
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ProjectPrecedentLinksUpdate(BaseModel):
    links: list[ProjectPrecedentLinkInput] = Field(default_factory=list)


class MappingPrecedentLinksUpdate(BaseModel):
    links: list[MappingPrecedentLinkInput] = Field(default_factory=list)


class ProjectCreateRequest(BaseModel):
    project_name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    status: ProjectStatus = "ACTIVE"
    metadata: dict[str, Any] = Field(default_factory=dict)
    precedent_links: list[ProjectPrecedentLinkInput] = Field(default_factory=list)


class ProjectTemplateTarget(BaseModel):
    logical_target_key: str
    table_name: str
    physical_fqn: str
    available: bool = True
    column_count: int = 0
    columns: list[dict[str, Any]] = Field(default_factory=list)
    missing_columns: list[str] = Field(default_factory=list)


class ProjectTemplateRecord(BaseModel):
    template_id: str
    template_version: str
    label: str
    source_systems: list[str] = Field(default_factory=list)
    target_contract_id: str
    target_contract_version: str
    target_database: str
    target_schema: str
    available_targets: list[ProjectTemplateTarget] = Field(default_factory=list)
    missing_targets: list[ProjectTemplateTarget] = Field(default_factory=list)
    unexpected_tables: list[str] = Field(default_factory=list)


class ProjectCreateFromTemplateRequest(ProjectCreateRequest):
    template_id: str = "CRM_MIGRATION"
    source_system_key: str = Field(min_length=1, max_length=100)
    bootstrap_mode: ProjectBootstrapMode = "AUTO"
    idempotency_key: str = Field(min_length=8, max_length=255)
    target_database: str | None = None
    target_schema: str | None = None
    selected_target_tables: list[str] | None = Field(default=None, max_length=1000)


class ProjectRecord(BaseModel):
    project_id: str
    project_name: str
    description: str | None = None
    status: str = "ACTIVE"
    created_by: str | None = None
    created_at: datetime | None = None
    # The person behind the latest change to the project or any of its mappings,
    # and ``updated_at`` is when that change happened.
    updated_by: str | None = None
    updated_at: datetime | None = None
    sttm_count: int = 0
    complete_count: int = 0
    partial_count: int = 0
    draft_count: int = 0
    total_mappings: int = 0
    mapped_count: int = 0
    coverage_percent: float = 0
    firm_value_count: int = 0
    sql_upload_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)
    linked_project_ids: list[str] = Field(default_factory=list)


class ProjectAttributeCreateRequest(BaseModel):
    attribute_name: str = Field(
        min_length=1,
        max_length=255,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    attribute_type: str = Field(
        min_length=1,
        max_length=50,
        pattern=r".*\S.*",
    )
    attribute_value: str = Field(max_length=16777216)


class ProjectAttributeBatchUpsertRequest(BaseModel):
    on_conflict: Literal["error", "review", "keep", "replace"] = "error"
    attributes: list[ProjectAttributeCreateRequest] = Field(
        default_factory=list,
        max_length=500,
    )


class ProjectAttributeBatchUpsertResponse(BaseModel):
    attributes: list["ProjectAttributeRecord"] = Field(default_factory=list)
    created_count: int = 0
    unchanged_count: int = 0
    updated_count: int = 0
    conflicting_names: list[str] = Field(default_factory=list)


class ProjectAttributeUpdateRequest(BaseModel):
    attribute_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    attribute_type: str | None = Field(default=None, min_length=1, max_length=50)
    attribute_value: str | None = Field(default=None, max_length=16777216)
    status: ProjectAttributeStatus | None = None


class ProjectAttributeImportRequest(BaseModel):
    source_project_id: str = Field(min_length=1)
    attribute_ids: list[str] = Field(default_factory=list)
    overwrite_existing: bool = False


class ProjectCustomRuleRenameRequest(BaseModel):
    rule_name: str = Field(min_length=1, max_length=255)
    expression: str | None = Field(default=None, max_length=16777216)


class ProjectCustomRuleSaveRequest(BaseModel):
    rule_name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    expression: str = Field(min_length=1, max_length=16777216)
    origin_sttm_id: str | None = None
    on_conflict: Literal["ask", "overwrite"] = "ask"


class ProjectCustomRuleRecord(BaseModel):
    rule_id: str
    project_id: str
    rule_name: str
    description: str | None = None
    expression: str
    source_references: list[str] = Field(default_factory=list)
    firm_value_references: list[str] = Field(default_factory=list)
    origin_sttm_id: str | None = None
    version: int = 1
    is_latest: bool = True
    family_key: str
    sql_hash: str
    status: str = "ACTIVE"
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    reused: bool = False


class ProjectAttributeUsages(BaseModel):
    """Where a firm value is used in its project, by name."""

    attribute_id: str
    attribute_name: str
    mappings: list[str] = Field(default_factory=list)
    custom_rules: list[str] = Field(default_factory=list)


class ProjectAttributeRecord(BaseModel):
    attribute_id: str
    project_id: str
    project_name: str | None = None
    attribute_name: str
    attribute_type: str
    attribute_value: str
    source_project_id: str | None = None
    source_project_name: str | None = None
    source_attribute_id: str | None = None
    status: str = "ACTIVE"
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class STTMCreateRequest(BaseModel):
    sttm_name: str | None = None
    description: str | None = None
    target_table: TableRef | None = None
    workspace_snapshot: WorkbenchContextSnapshotV1 | dict[str, Any] | None = None
    semantic_bundle_id: str | None = None
    semantic_bundle_hash: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    precedent_links: list[MappingPrecedentLinkInput] = Field(default_factory=list)


class STTMRecord(BaseModel):
    sttm_id: str
    project_id: str
    sttm_name: str | None = None
    description: str | None = None
    target_table: str | None = None
    current_version: int = 0
    has_unpublished_draft: bool = False
    status: str = "DRAFT"
    semantic_bundle_id: str | None = None
    semantic_bundle_hash: str | None = None
    last_snapshot_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # Who created the mapping, and who changed it last (display names where known).
    created_by: str | None = None
    updated_by: str | None = None
    # True while a publish of this mapping is running: set when it starts, cleared when it ends.
    publish_in_progress: bool = False
    publish_started_at: datetime | None = None
    mapping_count: int = 0
    mapped_count: int = 0
    coverage_percent: float = 0
    metadata: dict[str, Any] = Field(default_factory=dict)
    linked_mapping_ids: list[str] = Field(default_factory=list)
    # Fixed mapping numbers (creation order, archived and deleted mappings keep their
    # place): across all projects, and within the mapping's project. Set on list reads.
    serial: int | None = None
    project_serial: int | None = None


class STTMListItem(STTMRecord):
    """A mapping row in a paged list: its fixed mapping number and its project's name."""

    serial: int = 0
    project_name: str | None = None


class STTMPageTotals(BaseModel):
    total: int = 0
    complete: int = 0
    partial: int = 0
    draft: int = 0


class ProjectOption(BaseModel):
    project_id: str
    project_name: str


class STTMPageResponse(BaseModel):
    """One page of mappings, the match count, status totals over all matches, and project choices."""

    items: list[STTMListItem] = Field(default_factory=list)
    total: int = 0
    totals: STTMPageTotals = Field(default_factory=STTMPageTotals)
    projects: list[ProjectOption] = Field(default_factory=list)


class ProjectBootstrapResponse(BaseModel):
    project: ProjectRecord
    mappings: list[STTMRecord] = Field(default_factory=list)
    template: ProjectTemplateRecord
    bootstrap_status: str
    unavailable_target_tables: list[str] = Field(default_factory=list)


class SqlImportRecoverySelection(BaseModel):
    current_snapshot_id: str
    import_snapshot_id: str


class SqlImportRecoveryPreview(SqlImportRecoverySelection):
    aliases: list[str]


class STTMAutosaveRequest(BaseModel):
    sql_import_recovery: SqlImportRecoverySelection | None = None
    workspace_snapshot: WorkbenchContextSnapshotV1 | dict[str, Any]
    action: str = Field(
        default="workspace.autosaved",
        description=(
            "Optional action/event name such as mapping.accepted, mapping.rejected, "
            "mapping.edited, derived_source.saved, sql.validation_passed, or sql.validation_failed."
        ),
    )
    session_id: str | None = None
    thread_id: str | None = None
    semantic_bundle_id: str | None = None
    semantic_bundle_hash: str | None = None
    mapping_version: str | None = None
    agent_artifacts: list[dict[str, Any]] = Field(default_factory=list)
    fir_events: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class STTMAutosaveResponse(BaseModel):
    project_id: str
    sttm_id: str
    snapshot_id: str
    saved_source_count: int = 0
    saved_mapping_row_count: int = 0
    recorded_artifact_count: int = 0
    recorded_fir_event_count: int = 0
    semantic_bundle_id: str | None = None
    semantic_bundle_hash: str | None = None
    has_unpublished_draft: bool = True
    # False when the save matched the latest snapshot (e.g. reopening a mapping);
    # such saves do not move the mapping in "latest first" lists.
    content_changed: bool = True
    post_save_job_id: str | None = None
    post_save_job_status: str | None = None


class STTMPostSaveJobStatusResponse(BaseModel):
    job_id: str
    snapshot_id: str
    sttm_id: str
    project_id: str
    job_type: str
    status: str
    attempt_count: int = 0
    error_details: dict[str, Any] | None = None
    created_at: datetime | str | None = None
    updated_at: datetime | str | None = None
    completed_at: datetime | str | None = None


class STTMPublishRequest(BaseModel):
    request_id: str | None = Field(default=None, min_length=1, max_length=200)
    revision_note: str | None = None
    workspace_snapshot: WorkbenchContextSnapshotV1 | dict[str, Any] | None = None
    session_id: str | None = None
    thread_id: str | None = None
    semantic_bundle_id: str | None = None
    semantic_bundle_hash: str | None = None
    mapping_version: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class STTMPublishResponse(BaseModel):
    project_id: str
    sttm_id: str
    version_id: str
    version_number: int
    snapshot_id: str | None = None
    status: str
    semantic_bundle_id: str | None = None
    semantic_bundle_hash: str | None = None
    learning_job_id: str | None = None
    learning_status: str = "pending"


class STTMDetailResponse(BaseModel):
    project: ProjectRecord | None = None
    sttm: STTMRecord
    latest_snapshot: dict[str, Any] | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    mapping_rows: list[dict[str, Any]] = Field(default_factory=list)
    versions: list[dict[str, Any]] = Field(default_factory=list)
    agent_artifacts: list[dict[str, Any]] = Field(default_factory=list)


class ProjectsSummaryTotals(BaseModel):
    """Totals across every project matching the search, not just the returned page."""

    project_count: int = 0
    total_mappings: int = 0
    complete: int = 0
    in_progress: int = 0


class ProjectsSummaryResponse(BaseModel):
    """All projects and all STTMs returned in a single response to avoid N+1 fetching.

    With search/pagination query params, ``projects`` holds one page of the matching
    projects, ``total`` and ``totals`` describe all matches, and ``sttms`` is empty.
    """

    projects: list[ProjectRecord] = Field(default_factory=list)
    sttms: list[STTMRecord] = Field(default_factory=list)
    total: int | None = None
    totals: ProjectsSummaryTotals | None = None
