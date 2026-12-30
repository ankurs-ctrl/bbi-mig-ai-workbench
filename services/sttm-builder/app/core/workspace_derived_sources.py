"""Resolve saved and workspace-owned CTE dependencies without persisting them."""
from __future__ import annotations

import hashlib
import json
from typing import Callable

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope

from app.core.derived_source import DerivedSourceService
from app.core.exceptions import CteSourceInventoryError, SemanticAssetNotFoundError
from app.core.query_scope_contract import editable_scope_contract
from app.core.upload_reference_status import identifier_parts
from app.schema.common import TableRef
from app.schema.derived_source import DerivedSourceRecord
from app.schema.workspace_context import WorkspaceDerivedSourceRef


def workspace_derived_record(item: WorkspaceDerivedSourceRef, project_id: str | None) -> DerivedSourceRecord:
    payload = item.model_dump(mode="json")
    sql = str(item.sql_text or "").strip()
    if not sql:
        raise SemanticAssetNotFoundError(f"Selected CTE {item.id} has no workspace SQL.")
    DerivedSourceService._validate_select_only(sql)
    name = item.name or item.id
    scope = editable_scope_contract(sql, name)
    tables = [TableRef.model_validate(table) for table in item.base_source_tables]
    if not tables:
        for table_id in item.table_ids:
            parts = identifier_parts(table_id)
            if len(parts) == 3:
                tables.append(TableRef(database=parts[0], schema=parts[1], table=parts[2]))
    if not tables:
        raise CteSourceInventoryError(f"Selected CTE {item.id} has no complete physical source inventory.",
                                      cte_name=item.name or item.id)
    inventory = {(table.database, table.schema, table.table) for table in tables}
    parsed_sql = parse_one(sql, read="snowflake")
    # `sql` is a self-contained, standalone-executable statement: when this item
    # depends on ancestor CTEs, query_scope_contract.py splices their full
    # original definitions into a WITH wrapper purely so the statement can run
    # on its own. Those ancestor bodies are NOT this item's own relations - each
    # ancestor is independently validated against its own inventory at its own
    # turn in resolve_derived_closure's loop. Restrict this check to the scope
    # that is actually this item's own top-level definition, identified by
    # matching its CTE alias; a nested CTE's own physical relation (e.g.
    # BillingAddress -> ADDRESSES) must never be checked against SOURCE's
    # shallow one-level inventory.
    own_cte = next(
        (cte for cte in parsed_sql.find_all(exp.CTE) if cte.alias_or_name.upper() == name.upper()),
        None,
    )
    own_scope_ids = {id(node) for node in own_cte.this.walk()} if own_cte is not None else None
    for query_scope in traverse_scope(parsed_sql):
        if own_scope_ids is not None and id(query_scope.expression) not in own_scope_ids:
            continue
        for _, relation in query_scope.selected_sources.values():
            if not isinstance(relation, exp.Table):
                continue
            parts = identifier_parts(".".join(part.sql(dialect="snowflake") for part in relation.parts))
            matches = [table for table in inventory if parts and table[-len(parts):] == parts]
            if len(matches) != 1:
                raise CteSourceInventoryError(
                    f"CTE {item.id} contains a physical relation outside or ambiguous in its source inventory: {relation.name}",
                    cte_name=name, table_name=relation.name,
                )
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    projection = dict(payload.get("semantic_projection") or {})
    # Workspace edits are virtual context, never proof of a materialized view.
    projection.pop("materialization", None)
    projection.pop("physical_view_name", None)
    projection.update({
        "projection_profile": "derived_source_virtual", "semantic_source": "workspace_snapshot",
        "derived_source_id": item.id, "name": name, "sql_text": sql,
        "definition_sql": scope["definition_sql"], "query_scope": scope,
        "purpose": payload.get("purpose"), "description": payload.get("business_description"),
        "grain": payload.get("grain"), "keys": payload.get("keys") or [],
        "output_columns": item.output_columns,
        "column_semantics": payload.get("column_semantics") or [],
        "parent_derived_source_ids": payload.get("parent_derived_source_ids") or [],
        "source_dependency_hash": digest, "semantic_quality": payload.get("semantic_quality") or "incomplete",
    })
    return DerivedSourceRecord(
        derived_source_id=item.id, derived_source_name=name, sql_text=sql,
        definition_sql=scope["definition_sql"], query_scope=scope,
        source_tables=tables, base_source_tables=tables,
        parent_derived_source_ids=payload.get("parent_derived_source_ids") or [],
        output_columns=item.output_columns, column_semantics=payload.get("column_semantics") or [],
        semantic_projection=projection, purpose=payload.get("purpose"),
        business_description=payload.get("business_description"), grain=payload.get("grain"),
        keys=payload.get("keys") or [], project_id=project_id,
        upstream_hash=digest, source_dependency_hash=digest,
        semantic_quality=payload.get("semantic_quality") or "incomplete",
        selected_columns_by_table=item.selected_columns_by_table,
        filters=payload.get("filters") or [],
    )


def resolve_derived_closure(selected_ids: list[str], workspace_sources: list[WorkspaceDerivedSourceRef],
                            load_saved: Callable[[list[str]], list[DerivedSourceRecord]],
                            project_id: str | None) -> list[DerivedSourceRecord]:
    workspace = {item.id: item for item in workspace_sources}
    if len(workspace) != len(workspace_sources):
        raise SemanticAssetNotFoundError("Duplicate workspace CTE identities cannot be resolved safely.")
    records: dict[str, DerivedSourceRecord] = {}
    pending = set(selected_ids)
    while pending:
        saved_ids = sorted(pending - workspace.keys())
        fetched = {record.derived_source_id: record for record in load_saved(saved_ids)} if saved_ids else {}
        for source_id in sorted(pending):
            record = workspace_derived_record(workspace[source_id], project_id) if source_id in workspace else fetched.get(source_id)
            if record is None:
                raise SemanticAssetNotFoundError(f"Selected CTE dependency {source_id} is missing or not accessible.")
            if project_id and record.project_id and str(record.project_id) != str(project_id):
                raise SemanticAssetNotFoundError(f"CTE dependency {source_id} is not available in this project.")
            records[source_id] = record
        pending = {parent for record in records.values() for parent in record.parent_derived_source_ids if parent not in records}
    ordered: list[DerivedSourceRecord] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(source_id: str):
        if source_id in visiting:
            raise SemanticAssetNotFoundError(f"Cyclic CTE dependency: {source_id}")
        if source_id in visited:
            return
        visiting.add(source_id)
        for parent in records[source_id].parent_derived_source_ids:
            visit(parent)
        visiting.remove(source_id)
        visited.add(source_id)
        ordered.append(records[source_id])

    for source_id in sorted(selected_ids):
        visit(source_id)
    return ordered


def derived_revision_fingerprint(records: list[DerivedSourceRecord]) -> str:
    values = [record.model_dump(mode="json", exclude={"created_at", "updated_at", "reused"})
              for record in sorted(records, key=lambda record: record.derived_source_id)]
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()