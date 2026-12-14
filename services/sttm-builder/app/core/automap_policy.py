"""Auto-map-only evidence admission; stored learning and semantic assets stay intact."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

POLICY_VERSION = "bounded_learning_search_v2"
INITIAL_POSITIVE_LIMIT = 4
ACTIVE_POSITIVE_LIMIT = 4
SEARCH_MORE_ROUNDS = 2
DISCOVERY_IDS_PER_TARGET = 6
SEARCH_REASONS = frozenset({"no_applicable_pattern", "incompatible_precedent", "ambiguous_candidates", "missing_rule", "missing_dependency"})
TASK = (
    "Suggest mappings for the requested targets using current business semantics, "
    "relationships, selected CTEs and approved project Value bindings. Reuse applicable "
    "proven rules; request exact evidence when needed. Missing evidence is unresolved, "
    "not permission to invent sources, joins, firm values or transformations."
)


def negative_evidence(value: Any) -> bool:
    if isinstance(value, dict):
        if any(value.get(key) for key in (
            "correction_id", "incorrect_source", "incorrect_rule", "prevention_hint",
            "negative_conditions", "contradictions", "contradiction_count",
        )):
            return True
        return any(negative_evidence(child) for child in value.values())
    return any(negative_evidence(child) for child in value) if isinstance(value, list) else False


def focused_learning(learning: dict[str, Any]) -> dict[str, Any]:
    """Never promote cached comprehensive candidates into canonical positive evidence."""
    result = {"automap_policy_version": POLICY_VERSION}
    for key in ("mapping_intent", "project_context", "context_key", "linked_project_ids", "linked_mapping_ids",
                "retrieval_explanations", "mapping_precedents", "correction_history", "mandatory_negative_evidence"):
        if learning.get(key):
            result[key] = deepcopy(learning[key])
    if learning.get("fir_recommendations"):
        result["fir_recommendations"] = deepcopy(learning["fir_recommendations"][:3])
    # Negative evidence is not dependent on Search rank or positive admission.
    negatives = []
    for category, records in learning.items():
        if category in {"mapping_precedents", "correction_history", "mandatory_negative_evidence"} or not isinstance(records, list):
            continue
        negatives.extend({"category": category, "record": negative_projection(record)}
                         for record in records if negative_evidence(record))
    if negatives:
        result["mandatory_negative_evidence"] = [*result.get("mandatory_negative_evidence", []), *negatives]
    # Successful mandatory checks are evidence too: dropping them makes the
    # validator treat an optional Search outage as missing correction history.
    diagnostics = {key: deepcopy(value) for key, value in (learning.get("retrieval_diagnostics") or {}).items()
                   if key in {"correction_history", "project_context"}
                   or (isinstance(value, dict) and value.get("status") == "error"
                       and key in {"mapping_precedents", "links"})}
    if diagnostics:
        result["retrieval_diagnostics"] = diagnostics
    return result


def source_preparation_issues(context: dict[str, Any]) -> list[dict[str, Any]]:
    """Report structural gaps without guessing a driver or rejecting unused tables."""
    graph = context.get("relation_graph") or {}
    nodes = {node.get("relation_id"): node for node in graph.get("nodes", []) if node.get("relation_id")}
    if not nodes:
        return []
    workspace = context.get("workspace_context") or {}
    driver = workspace.get("driving_relation_id")
    table = context.get("driving_table") or {}
    if not driver and table:
        fqn = ".".join(str(table.get(key) or "") for key in ("database", "schema", "table"))
        matches = [identity for identity, node in nodes.items() if identity.upper() == fqn.upper()
                   or ".".join(str((node.get("table") or {}).get(key) or "")
                               for key in ("database", "schema", "table")).upper() == fqn.upper()]
        if len(matches) == 1:
            driver = matches[0]
    if not driver or driver not in nodes:
        return [{"code": "DRIVER_UNRESOLVED", "severity": "input_required",
                 "message": "Choose an explicit selected driving relation; table order is not population evidence."}]
    connected = {driver}
    edges = graph.get("edges") or []
    while True:
        expanded = connected | {edge.get("right_relation_id") for edge in edges
                                if edge.get("left_relation_id") in connected and (edge.get("conditions") or edge.get("additional_predicate"))}
        expanded |= {edge.get("left_relation_id") for edge in edges
                     if edge.get("right_relation_id") in connected and (edge.get("conditions") or edge.get("additional_predicate"))}
        expanded &= nodes.keys()
        if expanded == connected:
            break
        connected = expanded
    missing = sorted(nodes.keys() - connected)
    return [{"code": "SELECTED_RELATIONS_DISCONNECTED", "severity": "warning", "relations": missing,
             "message": "These selected relations have no explicit join path from the driver. Only proposals requiring them are blocked; internal lineage is not an outer join."}] if missing else []


def retrieval_diagnostic_summary(value: Any) -> dict[str, Any]:
    """Persist only diagnostic identifiers, never raw exception or query bodies."""
    import re

    if not isinstance(value, dict):
        return {}
    summary = {key: value[key] for key in ("status", "route")
               if isinstance(value.get(key), str)
               and re.fullmatch(r"[A-Za-z0-9_:-]{1,64}", value[key])}
    errors = []
    raw_errors = value.get("errors")
    for item in (raw_errors if isinstance(raw_errors, list) else [])[:10]:
        if not isinstance(item, dict):
            continue
        error = {key: item[key] for key in ("service", "error_type", "error_code", "request_id", "category")
                 if isinstance(item.get(key), str)
                 and re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", item[key])}
        status = item.get("http_status")
        if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
            error["http_status"] = status
        if error:
            errors.append(error)
    if errors:
        summary["errors"] = errors
    return summary


def negative_projection(value: Any) -> Any:
    if isinstance(value, dict):
        keys = {"pattern_id", "learning_id", "correction_id", "target_column", "target_attribute",
                "target_columns", "incorrect_source", "incorrect_rule", "correct_source", "correct_rule",
                "incorrect_decision", "correct_decision", "scope_hash",
                "prevention_hint", "negative_conditions", "contradictions", "contradiction_count",
                "superseded_by", "validation_status", "summary", "target_contract"}
        return {key: deepcopy(child) if key in keys else negative_projection(child)
                for key, child in value.items() if key in keys or negative_evidence(child)}
    if isinstance(value, list):
        return [negative_projection(child) for child in value if negative_evidence(child)]
    return deepcopy(value)


def preparation_hash(context: Any) -> str:
    from app.core.automap_retrieval import digest
    payload = context.model_dump(mode="json", exclude_none=True)
    return digest({"policy_version": POLICY_VERSION, **{key: payload.get(key) for key in (
        "semantic_bundle_id", "semantic_context", "source_tables", "target_table", "driving_table",
        "selected_columns_by_table", "mapping_intent", "relation_graph", "learning_context",
    )}})


def evidence_route(learning: dict[str, Any]) -> dict[str, Any]:
    selected = bool(learning.get("linked_mapping_ids") or learning.get("linked_project_ids"))
    return {"mode": "selected_precedent" if selected else "search",
            "linked_mapping_ids": list(learning.get("linked_mapping_ids") or []),
            "linked_project_ids": list(learning.get("linked_project_ids") or [])}


def record_identity(record: dict[str, Any]) -> str:
    pattern = record.get("pattern") or record
    return str(pattern.get("pattern_id") or record.get("knowledge_id") or pattern.get("learning_id") or "")


def positive_rank(record: dict[str, Any]) -> tuple:
    pattern = record.get("pattern") or record
    validation = str(pattern.get("validation_status") or record.get("validation_status") or "").lower()
    provenance = pattern.get("provenance") or {}
    # Only a validated timestamp is a recency signal. Ordinary UPDATED_AT can
    # change because an identical observation was replayed or enriched.
    validated_at = str(record.get("published_at") or provenance.get("published_at") or provenance.get("validated_at") or pattern.get("validated_at") or "")
    try:
        validated_time = datetime.fromisoformat(validated_at.replace("Z", "+00:00"))
        if validated_time.tzinfo is None:
            validated_time = validated_time.replace(tzinfo=timezone.utc)
        recency = -validated_time.timestamp()
    except ValueError:
        recency = float("inf")
    return (int(str(record.get("tier") or "T9").removeprefix("T")), record.get("decision") == "unresolved", int(record.get("compatibility_tier", 99)),
            {"published": 0, "validated": 1, "approved": 1, "accepted": 2, "promoted": 2}.get(validation, 9),
            -int(pattern.get("support_count") or 0), -float(pattern.get("confidence") or 0),
            recency, record_identity(record))


def select_positive_evidence(categories: dict[str, list[Any]], *, limit: int) -> dict[str, list[Any]]:
    """Allocate one quota across positive channels; mandatory negatives never compete."""
    selected = {}
    ranked = []
    for category, records in categories.items():
        for record in records:
            if category == "mandatory_negative_evidence":
                selected.setdefault(category, []).append(deepcopy(record))
            elif negative_evidence(record):
                selected.setdefault("mandatory_negative_evidence", []).append({"category": category, "record": negative_projection(record)})
            elif isinstance(record, dict) and record_identity(record):
                pattern = record.get("pattern") or record
                if record.get("mandatory") or (pattern.get("provenance") or {}).get("evidence_class") == "explicit_user_correction":
                    selected.setdefault(category, []).append(deepcopy(record))
                else:
                    ranked.append((positive_rank(record), category, record))
    mandatory_ids = {record_identity(record) for records in selected.values() for record in records}
    seen = set()
    for _rank, category, record in sorted(ranked, key=lambda item: item[0]):
        identity = record_identity(record)
        if identity in seen or identity in mandatory_ids:
            continue
        if len(seen) >= limit:
            break
        seen.add(identity)
        selected.setdefault(category, []).append(deepcopy(record))
    return selected


# These fields describe generation/profiling, not business or execution semantics.
# Everything else is retained; in particular unknown/false values are not pruned.
DEFERRED_SEMANTIC_FIELDS = frozenset({
    "profiling", "profiling_stats", "profile", "statistics",
    "sample_data", "histogram", "value_distribution", "top_values", "min_value",
    "max_value", "null_count", "row_count", "distinct_count", "generation_history",
    "generated_at", "updated_at", "created_at", "ddl", "yaml", "ddl_text", "ca_yaml_model",
})


def semantic_projection(value: Any) -> Any:
    """Defer known raw fields; never rewrite/truncate SQL or business descriptions."""
    if isinstance(value, dict):
        return {key: ([str(item)[:120] for item in child[:5]] if key == "sample_values" and isinstance(child, list)
                     else semantic_projection(child)) for key, child in value.items()
                if key not in DEFERRED_SEMANTIC_FIELDS}
    if isinstance(value, list):
        return [semantic_projection(child) for child in value]
    return deepcopy(value)