from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schema.common import TableRef
from app.schema.sttm_builder import RelationshipContextItem


class DerivedSourcePreviewColumn(BaseModel):
    name: str
    data_type: str
    is_primary_key: bool = False


class ExistingDerivedSource(BaseModel):
    relation_id: str = Field(min_length=1, max_length=1024)
    alias: str = Field(min_length=1, max_length=1024)
    sql_text: str | None = Field(default=None, max_length=5 * 1024 * 1024)
    definition_sql: str | None = Field(default=None, max_length=5 * 1024 * 1024)
    query_scope: dict[str, Any] | None = None
    original_cte_name: str | None = None


class DerivedSourceParseRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=5 * 1024 * 1024)
    existing_derived_sources: list[ExistingDerivedSource] = Field(default_factory=list, max_length=100)


class DerivedSourceRenderRequest(DerivedSourceParseRequest):
    scope_id: str
    expected_definition_hash: str = Field(min_length=64, max_length=64)
    definition_sql: str = Field(min_length=1, max_length=5 * 1024 * 1024)


class DerivedSourcePreviewRow(BaseModel):
    values: dict[str, Any]


class DerivedSourceDefinition(BaseModel):
    derived_source_id: str | None = None
    derived_source_name: str = Field(min_length=1)
    sql_text: str = Field(min_length=1)
    definition_sql: str | None = None
    query_scope: dict[str, Any] = Field(default_factory=dict)
    source_tables: list[TableRef] = Field(min_length=1)
    parent_derived_source_ids: list[str] = Field(default_factory=list)
    driving_table: TableRef | None = None
    relationships: list[RelationshipContextItem] = Field(default_factory=list)
    filters: list[dict[str, Any]] = Field(default_factory=list)
    selected_columns_by_table: dict[str, list[str]] = Field(default_factory=dict)
    purpose: str | None = None
    business_description: str | None = None
    output_columns: list[dict[str, Any]] = Field(default_factory=list)
    column_semantics: list[dict[str, Any]] = Field(default_factory=list)
    grain: str | None = None
    keys: list[str] = Field(default_factory=list)
    generated_by_request_id: str | None = None
    # Derived sources are reused within a project; names are unique per project.
    project_id: str | None = None
    sttm_id: str | None = None
    # What to do when another derived source in the project already has this
    # name: ask (409), overwrite it (same id, version + 1) or save NAME_vN.
    on_conflict: Literal["ask", "overwrite", "new_version"] = "ask"


class DerivedSourceValidateRequest(DerivedSourceDefinition):
    pass


class DerivedSourceValidateResponse(BaseModel):
    valid: bool = True
    message: str
    sql_text: str | None = None
    preview_columns: list[DerivedSourcePreviewColumn]
    preview_rows: list[DerivedSourcePreviewRow]


class DerivedSourceRecord(DerivedSourceDefinition):
    derived_source_id: str
    preview_columns: list[DerivedSourcePreviewColumn] = Field(default_factory=list)
    base_source_tables: list[TableRef] = Field(default_factory=list)
    lineage_depth: int = 0
    semantic_bundle_id: str | None = None
    semantic_view_name: str | None = None
    semantic_level: str | None = None
    semantic_projection: dict[str, Any] = Field(default_factory=dict)
    upstream_hash: str | None = None
    source_dependency_hash: str | None = None
    physical_view_name: str | None = None
    semantic_quality: str = "incomplete"
    created_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    is_active: bool = True
    version: int = 1
    is_latest: bool = True
    family_key: str | None = None
    sql_hash: str | None = None
    origin_sttm_id: str | None = None
    # True when an identical SQL already existed and was returned unchanged.
    reused: bool = False
