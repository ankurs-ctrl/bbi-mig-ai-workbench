from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_serializer

from app.schema.common import TableRef


class SchemaItem(BaseModel):
    schema_name: str
    created: datetime


class DatabaseItem(BaseModel):
    database_name: str
    created: datetime
    schemas: list[SchemaItem]


class TableItem(BaseModel):
    table_name: str
    row_count: Optional[int] = None
    column_count: int = 0


class ColumnItem(BaseModel):
    column_name: str
    data_type: str
    is_nullable: str
    ordinal_position: int
    comment: Optional[str]
    is_primary_key: bool = False
    is_foreign_key: bool = False


class TableAttributes(BaseModel):
    table: TableRef
    columns: list[ColumnItem]


class RelationshipColumnMapping(BaseModel):
    left_column: str
    right_column: str
    operator: str = "="
    connector: Literal["AND", "OR"] | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_connector(self, serializer, _info):
        payload = serializer(self)
        if isinstance(payload, dict) and payload.get("connector") is None:
            payload.pop("connector", None)
        return payload


class RelationshipItem(BaseModel):
    id: str
    left_table: TableRef
    right_table: TableRef
    left_relation_id: str | None = None
    right_relation_id: str | None = None
    constraint_name: str | None = None
    join_type: str = "INNER"
    conditions: list[RelationshipColumnMapping]
    source: str = "FOREIGN_KEY"
    locked: bool = True
    review_required: bool = False
    confidence: float | None = None
    review_reason: str | None = None
    evidence: dict[str, Any] | None = None


class RelationshipDiscoveryResponse(BaseModel):
    """Active joins and the complete semantic recommendation set for a selection."""

    active: list[RelationshipItem] = []
    recommendations: list[RelationshipItem] = []


class DerivedRelationshipSource(BaseModel):
    id: str = Field(min_length=1, max_length=256)
    sql: str = Field(min_length=1, max_length=100000)


class RelationshipRequest(BaseModel):
    tables: list[TableRef]
    derived_sources: list[DerivedRelationshipSource] = Field(default_factory=list, max_length=20)


class RelationshipReviewRequest(BaseModel):
    relationship: RelationshipItem
    outcome: Literal["accepted", "rejected", "used"]
    project_id: str | None = None
    sttm_id: str | None = None
    context_hash: str | None = None


class ListDatabasesRequestData(BaseModel):
    pass


class ListSchemasRequestData(BaseModel):
    database: str


class ListTablesRequestData(BaseModel):
    database: str
    schema: str


class ListAttributesRequestData(BaseModel):
    tables: list[str]
