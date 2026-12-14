"""Versioned capture metadata; model confidence and origin never establish trust."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Any


EVIDENCE_VERSION = "mapping_evidence_v1"
TRUSTED_STAGES = frozenset({"accepted", "corrected", "validated", "published"})


def durable_event_id(event_type: str, request_id: str) -> str:
    return "event_" + hashlib.sha256(f"{event_type}:{request_id}".encode("utf-8")).hexdigest()[:20]


def captured_learning_key(agent_type: str, learning_type: str, attributes: dict[str, Any]) -> str | None:
    receipt = attributes.get("learning_evidence") or {}
    if attributes.get("trust_stage") not in TRUSTED_STAGES or not attributes.get("target_column"):
        return None
    identity = [EVIDENCE_VERSION, agent_type, learning_type, str(receipt.get("project_id") or ""),
                str(receipt.get("sttm_id") or ""), str(receipt.get("event_id") or ""),
                str(attributes.get("target_column") or ""), str(attributes.get("name") or ""),
                str(attributes.get("left_table") or ""), str(attributes.get("right_table") or "")]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def capture_attributes(attributes: dict[str, Any], entity_ids: dict[str, Any] | None) -> dict[str, Any]:
    """Only explicit durable capture receipts can promote newly written learning.

    Receipts are supplied by application persistence, not inferred from a model's
    outcome/provenance text. Legacy records need separate provenance reconciliation.
    """
    result = deepcopy(attributes)
    receipt = result.get("learning_evidence")
    owner = entity_ids or {}
    stage = "observation"
    if isinstance(receipt, dict) and receipt.get("contract_version") == EVIDENCE_VERSION:
        candidate = receipt.get("stage")
        bound = all(
            str(receipt.get(key) or "") == str(owner.get(key) or "") and bool(owner.get(key))
            for key in ("project_id", "sttm_id")
        )
        durable = bool(receipt.get("snapshot_id") and receipt.get("event_id"))
        supported = (
            candidate == "published" and bool(receipt.get("version_id"))
            or candidate in {"accepted", "corrected"} and bool(receipt.get("actor_id"))
            or candidate == "validated" and bool(receipt.get("validation_receipt_id"))
        )
        if bound and durable and supported and candidate in TRUSTED_STAGES:
            stage = candidate
    result["learning_contract_version"] = EVIDENCE_VERSION
    result["trust_stage"] = stage
    # Corrected denotes an explicit user decision, not automatically SQL validation.
    result["validation_status"] = stage
    return result


def capture_evidence_ids(attributes: dict[str, Any]) -> list[str]:
    receipt = attributes.get("learning_evidence")
    if attributes.get("trust_stage") not in TRUSTED_STAGES or not isinstance(receipt, dict):
        return []
    return sorted({str(receipt[key]) for key in (
        "event_id", "snapshot_id", "version_id", "validation_receipt_id"
    ) if receipt.get(key)})


def changed_mapping_rows(snapshot: dict[str, Any], previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Compare executable row contracts, excluding confidence and UI-only churn."""
    fields = ("target_column", "target_type", "source_columns", "source_dependencies", "mapping_mode",
              "constant_value", "attribute_name", "value_binding_ids", "rule", "expression",
              "natural_language_rule", "status", "manually_saved", "accepted", "learning_action", "learning_origin")
    previous_rows = {str(row.get("target_column")): row for row in (previous or {}).get("mapping_rows") or []
                     if isinstance(row, dict)}
    changed = []
    for row in snapshot.get("mapping_rows") or []:
        if not isinstance(row, dict) or not row.get("target_column"):
            continue
        before = previous_rows.get(str(row["target_column"]))
        if before is None or any(row.get(field) != before.get(field) for field in fields):
            changed.append(deepcopy(row))
    return changed


def requires_learning_projection(snapshot: dict[str, Any], previous: dict[str, Any] | None,
                                 *, project_id: str, sttm_id: str, actor_id: str | None) -> bool:
    """Draft recovery is not a feedback event; only durable decisions need FIR."""
    from app.core.saved_mapping_validation import has_new_validation_request

    return bool(manual_mapping_decisions(snapshot, previous, project_id=project_id,
                                        sttm_id=sttm_id, actor_id=actor_id)
                or has_new_validation_request(snapshot, previous))


def mapping_decision(row: dict[str, Any]) -> dict[str, Any]:
    """The executable decision, not its confidence, display label or UI state."""
    from app.core.mapping_contracts import published_expression

    return {
        "source_columns": sorted(row.get("source_columns") or row.get("source_attributes") or []),
        "source_dependencies": sorted(row.get("source_dependencies") or []),
        "mapping_mode": row.get("mapping_mode") or "source",
        "expression": published_expression(row),
        "constant_value": row.get("constant_value"),
        "attribute_name": row.get("attribute_name"),
        "value_binding_ids": sorted(row.get("value_binding_ids") or []),
    }


def correction_scope_hash(snapshot: dict[str, Any]) -> str:
    """Bind negative decisions to the saved source and population contract."""
    scope = {key: snapshot.get(key) for key in (
        "source_tables", "target_table", "driving_table", "driving_relation_id",
        "derived_sources", "relationships", "filters", "relation_graph",
    )}
    return hashlib.sha256(json.dumps(scope, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _explicit_saved_acceptance(row: dict[str, Any], snapshot: dict[str, Any]) -> bool:
    """A saved human decision is acceptance; populated/validated AI SQL is not.

    Legacy manual saves bind acceptance to the persisted row itself. When a
    definition-bound validation marker exists, a failed or stale marker revokes
    that acceptance rather than falling back to the legacy flag.
    """
    if (row.get("manually_saved") is not True
            or row.get("manually_edited_after_auto_map") is True
            or row.get("accepted") is False
            or any(isinstance(issue, dict) and issue.get("severity") == "error"
                   for issue in row.get("draft_issues") or [])):
        return False
    proof = row.get("validation")
    if proof is None:
        return True
    if not isinstance(proof, dict) or proof.get("result") != "valid":
        return False
    # Same definition contract as rowDefinitionSignature; validation is only a
    # freshness check here, never the source of the explicit acceptance.
    definition = {
        "mode": row.get("mapping_mode") or "source", "constant": row.get("constant_value"),
        "attribute": row.get("attribute_name"), "rule": row.get("rule") or "Direct",
        "expression": row.get("expression"), "nlRule": row.get("natural_language_rule"),
        "dependencies": row.get("source_dependencies") or [], "values": row.get("value_binding_ids") or [],
    }
    for saved, field in (("target_column", "target"), ("target_type", "targetType")):
        if saved in row:
            definition[field] = row[saved]
    if row.get("source_columns"):
        definition["source"] = row["source_columns"]
    elif "source_column" in row:
        definition["source"] = row["source_column"]
    definitions = [definition]
    if "source" not in definition:
        # Snapshot serialization stores [] for both an absent sourceColumn and
        # explicit null. Both describe the same source-free Value definition.
        definitions.append({**definition, "source": None})
    signatures = {hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8")).hexdigest()
                  for value in definitions}
    source_proof = next((item for item in reversed(snapshot.get("validation_history") or [])
                         if isinstance(item, dict) and item.get("kind") == "source_selection_validation"), None)
    return bool(proof.get("contextSignature") and proof.get("definitionSignature") in signatures
                and (source_proof is None or (source_proof.get("valid") is True
                     and source_proof.get("synced") is True
                     and source_proof.get("contextSignature") == proof["contextSignature"])))


def manual_mapping_decisions(
    snapshot: dict[str, Any], previous: dict[str, Any] | None,
    *, project_id: str, sttm_id: str, actor_id: str | None,
) -> list[dict[str, Any]]:
    """Mint row receipts only after persistence, for explicitly saved changes.

    A prior explicitly accepted decision is negative only within an unchanged population.
    Generation, unsaved editing, confidence churn and save replay are not actions.
    """
    if not actor_id or not snapshot.get("snapshot_id"):
        return []
    prior_rows = {str(row.get("target_column")): row for row in (previous or {}).get("mapping_rows") or []
                  if isinstance(row, dict)}
    scope_hash = correction_scope_hash(snapshot)
    same_scope = previous is not None and correction_scope_hash(previous) == scope_hash
    decisions = []
    for row in changed_mapping_rows(snapshot, previous):
        if (row.get("manually_saved") is not True
                or row.get("manually_edited_after_auto_map") is True
                or any(isinstance(issue, dict) and issue.get("severity") == "error"
                       for issue in row.get("draft_issues") or [])
                or str(row.get("status") or "").lower() != "mapped"):
            continue
        target = str(row["target_column"])
        before = prior_rows.get(target)
        after_decision = mapping_decision(row)
        before_decision = mapping_decision(before) if before else None
        if before_decision == after_decision and before.get("manually_saved") is True:
            continue
        corrected = bool(same_scope and before and _explicit_saved_acceptance(before, previous)
                         and before_decision != after_decision)
        stage = "corrected" if corrected else "accepted"
        identity = json.dumps([project_id, sttm_id, snapshot["snapshot_id"], target, stage])
        request_id = "manual-save-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        decisions.append({
            "row": row, "before": before_decision if corrected else None, "after": after_decision,
            "scope_hash": scope_hash,
            "receipt": {"contract_version": EVIDENCE_VERSION, "stage": stage,
                        "project_id": project_id, "sttm_id": sttm_id, "target_column": target,
                        "snapshot_id": snapshot["snapshot_id"], "request_id": request_id,
                        "event_id": durable_event_id(f"mapping.{stage}", request_id), "actor_id": actor_id},
        })
    return decisions


def repeats_rejected_decision(correction: dict[str, Any], mapping: dict[str, Any],
                              workspace: dict[str, Any]) -> bool:
    before = correction.get("incorrect_decision")
    if isinstance(before, dict):
        return bool(correction.get("scope_hash") == correction_scope_hash(workspace)
                    and mapping_decision(mapping) == before
                    and before != correction.get("correct_decision"))
    # Legacy source-only corrections cannot prohibit an unchanged valid source
    # when the user's correction concerned only a transformation rule.
    incorrect = set(correction.get("incorrect_source") or [])
    correct = set(correction.get("correct_source") or [])
    return bool(incorrect and incorrect != correct
                and set(mapping.get("source_attributes") or []) == incorrect)