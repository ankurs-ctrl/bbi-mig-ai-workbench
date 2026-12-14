"""Independently validate saved row contracts; browser markers only trigger a check."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from app.core.mapping_contracts import has_mapping_definition
from app.core.mapping_sql import MappingSqlService
from app.schema.mapping_sql import MappingSqlCompileRequest, MappingSqlMappingItem
from app.schema.sttm_builder import RelationGraphContext


def has_new_validation_request(snapshot: dict[str, Any], previous: dict[str, Any] | None) -> bool:
    def key(value):
        return json.dumps(value, sort_keys=True, default=str)
    prior = {key(item) for item in (previous or {}).get("validation_history") or [] if isinstance(item, dict)}
    return any(isinstance(item, dict) and item.get("kind") == "mapping_sql_validation"
               and item.get("valid") is not False and item.get("signature") and key(item) not in prior
               for item in snapshot.get("validation_history") or [])


def validate_saved_mapping(snapshot: dict[str, Any], *, project_id: str, compiler: MappingSqlService,
                           project_attributes: list[Any]) -> dict[str, Any]:
    """Compile only current mapped rows, with current project Values, using EXPLAIN.

    Never validate a stored client SQL string or treat a client signature as proof.
    No target DML, model request or data preview is executed here.
    """
    if not snapshot.get("snapshot_id"):
        raise ValueError("Validation requires a persisted snapshot")
    if compiler._session is None:
        raise ValueError("Validation requires a Snowflake execution session")
    graph = RelationGraphContext.model_validate(snapshot.get("relation_graph") or {})
    graph = MappingSqlService.with_project_values(graph, project_attributes)
    filters = snapshot.get("filters") or {}
    if not isinstance(filters, dict):
        raise ValueError("Unsupported saved population contract")
    rows = [row for row in snapshot.get("mapping_rows") or []
            if isinstance(row, dict) and (has_mapping_definition(row)
                or str(row.get("status") or "").lower() == "mapped")]
    if any(not has_mapping_definition(row) for row in rows):
        raise ValueError("Validation requires concrete mapped definitions")
    targets = [str(row.get("target_column") or "") for row in rows]
    if not rows or any(not target for target in targets) or len(set(targets)) != len(targets):
        raise ValueError("Validation requires unique mapped targets")
    mappings = []
    binding_ids = {binding.binding_id for binding in graph.value_bindings}
    for row in rows:
        value = {**row, "status": "MAPPED"}
        if value.get("mapping_mode") in {"constant", "attribute"}:
            binding_id = f"value:{value.get('id')}"
            if binding_id not in binding_ids:
                raise ValueError("Saved Value mapping has no row-owned binding")
            value["value_binding_ids"] = [binding_id]
        mappings.append(MappingSqlMappingItem.model_validate(value))
    request = MappingSqlCompileRequest(
        relation_graph=graph, mappings=mappings, target_table=snapshot.get("target_table"),
        driving_relation_id=snapshot.get("driving_relation_id"), project_id=project_id,
        where_predicates=[filters["filter_sql"]] if filters.get("filter_sql") else [],
        group_by_expressions=[filters["group_by_sql"]] if filters.get("group_by_sql") else [],
        order_by_expressions=[filters["order_by_sql"]] if filters.get("order_by_sql") else [],
        validate_with_explain=True, allow_unresolved_placeholders=False,
    )
    result = compiler.compile(request)
    if not result.valid or not result.ready or result.unresolved_placeholders:
        raise ValueError("Saved mapping is not compiler-ready")
    contract_hash = hashlib.sha256(request.model_dump_json().encode("utf-8")).hexdigest()
    sql_hash = hashlib.sha256(result.preview_sql.encode("utf-8")).hexdigest()
    return {"validation_kind": "snowflake_explain", "contract_hash": contract_hash, "sql_hash": sql_hash,
            "target_columns": targets, "rows": rows, "business_correctness_verified": False}