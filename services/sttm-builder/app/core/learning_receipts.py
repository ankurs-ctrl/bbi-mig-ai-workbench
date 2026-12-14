"""Check claimed capture authority against durable events and owned snapshots."""
from __future__ import annotations

import json
from typing import Any

from app.core.learning_evidence import capture_attributes, correction_scope_hash, mapping_decision


def _object(value):
    return json.loads(value) if isinstance(value, str) else value if isinstance(value, dict) else {}


def receipt_matches(attributes: dict[str, Any], owner: dict[str, Any], record: dict[str, Any]) -> bool:
    stage = capture_attributes(attributes, owner)["trust_stage"]
    if stage == "observation":
        return False
    receipt = attributes["learning_evidence"]
    if any(str(record.get(column) or "") != str(receipt.get(field) or "") for column, field in (
        ("SNAPSHOT_ID", "snapshot_id"), ("PROJECT_ID", "project_id"), ("STTM_ID", "sttm_id"), ("EVENT_ID", "event_id"),
    )):
        return False
    if record.get("RUNTIME_SUPPRESSED"):
        return False
    expected_event = {"accepted": "mapping.accepted", "corrected": "mapping.corrected",
                      "validated": "mapping.compiler_validated", "published": "sttm.published"}[stage]
    if record.get("EVENT_TYPE") != expected_event:
        return False
    event = _object(record.get("EVENT_PAYLOAD"))
    snapshot = _object(record.get("SNAPSHOT_PAYLOAD"))
    if stage in {"accepted", "corrected"}:
        if str(record.get("USER_ID") or "") != str(receipt.get("actor_id") or ""):
            return False
        if event.get("learning_evidence") != receipt:
            return False
    elif stage == "published":
        if str(record.get("VERSION_ID") or "") != str(receipt.get("version_id") or ""):
            return False
    else:
        if (receipt.get("validation_receipt_id") != record.get("EVENT_ID")
                or event.get("validation_kind") != "snowflake_explain"
                or any(not receipt.get(key) or event.get(key) != receipt[key] for key in ("contract_hash", "sql_hash"))):
            return False
    target = attributes.get("target_column")
    if target:
        rows = [row for row in snapshot.get("mapping_rows") or [] if isinstance(row, dict)
                and row.get("target_column") == target and str(row.get("status") or "").lower() == "mapped"]
        if len(rows) != 1:
            return False
        if stage == "validated" and target not in (event.get("target_columns") or []):
            return False
        decision = attributes.get("canonical_decision") or attributes.get("correct_decision")
        if not isinstance(decision, dict) or decision != mapping_decision(rows[0]):
            return False
        if stage in {"accepted", "corrected"} and (
                receipt.get("target_column") != target or event.get("target_column") != target
                or event.get("after") != decision):
            return False
        if attributes.get("canonical_decision") is not None:
            if (sorted(attributes.get("source_columns") or []) != decision["source_columns"]
                    or str(attributes.get("expression") or "") != decision["expression"]):
                return False
        if stage == "corrected" and (event.get("before") != attributes.get("incorrect_decision")
                                      or event.get("after") != decision):
            # Positive column/transformation projections have the same corrected
            # receipt, but only mapping_correction records carry the rejected body.
            if attributes.get("incorrect_decision") is not None or event.get("after") != decision:
                return False
        if attributes.get("incorrect_decision") is not None and (
                stage != "corrected" or attributes.get("scope_hash") != event.get("scope_hash")
                or attributes.get("scope_hash") != correction_scope_hash(snapshot)):
            return False
    elif stage != "published":
        return False  # Row-scoped receipts cannot authorize arbitrary structural rules.
    elif "query_shape" in attributes:
        if not any(attributes["query_shape"] == snapshot.get(key) for key in
                   ("filters", "filter_conditions", "grouping", "group_by", "sorting", "order_by")):
            return False
    elif "sql" in attributes:
        if not any(attributes.get("name") == str(item.get("name") or item.get("id") or item.get("alias") or "derived_source")
                   and attributes["sql"] == (item.get("sql_text") or item.get("sql") or item.get("query"))
                   for item in snapshot.get("ctes", snapshot.get("derived_sources")) or [] if isinstance(item, dict)):
            return False
    elif "left_table" in attributes:
        if not any(attributes["left_table"] == str(item.get("left_table") or item.get("source_table") or "")
                   and attributes.get("right_table") == str(item.get("right_table") or item.get("target_table") or "")
                   and attributes.get("join_type") == str(item.get("join_type") or item.get("type") or "INNER")
                   and attributes.get("condition") == (item.get("sql_predicate") or item.get("additional_predicate")
                       or item.get("condition") or item.get("conditions") or item.get("on"))
                   for item in snapshot.get("relationships", snapshot.get("joins")) or [] if isinstance(item, dict)):
            return False
    elif "validation" in attributes:
        if attributes["validation"] != (snapshot.get("validation") or snapshot.get("validation_history")):
            return False
    else:
        return False
    return True


def verify_receipts(session: Any, settings: Any, entries: list[tuple[str, dict, dict]]) -> set[str]:
    claimed = [(identity, attrs, owner) for identity, attrs, owner in entries
               if capture_attributes(attrs, owner)["trust_stage"] != "observation"]
    if not claimed:
        return set()
    events = sorted({str(attrs["learning_evidence"]["event_id"]) for _, attrs, _ in claimed})
    table = settings.qualify_metadata_object_name
    rows = session.sql(
        "SELECT e.EVENT_ID, e.EVENT_TYPE, e.EVENT_PAYLOAD, e.USER_ID, s.SNAPSHOT_ID, "
        "s.PROJECT_ID, s.STTM_ID, s.SNAPSHOT_PAYLOAD, s.RUNTIME_SUPPRESSED, v.VERSION_ID "
        f"FROM {table(getattr(settings, 'snowflake_fir_events_table', 'TBL_WORKBENCH_FIR_EVENTS'))} e "
        f"JOIN {table(getattr(settings, 'snowflake_workspace_snapshots_table', 'TBL_WORKSPACE_SNAPSHOTS'))} s "
        "ON s.SNAPSHOT_ID = e.SNAPSHOT_ID "
        f"LEFT JOIN {table('TBL_STTM_VERSIONS')} v ON v.SNAPSHOT_ID = s.SNAPSHOT_ID "
        "AND TO_VARCHAR(v.STTM_ID) = s.STTM_ID "
        f"WHERE e.EVENT_ID IN ({','.join('?' for _ in events)})",
        params=events,
    ).collect()
    records = [row.as_dict() for row in rows]
    return {identity for identity, attrs, owner in claimed
            if any(receipt_matches(attrs, owner, record) for record in records)}