"""Value-free, invocation-local accounting of prepared versus dispatched context."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any


EVIDENCE_CATEGORIES = (
    "fir_learnings", "source_agent_learnings", "similar_mappings", "semantic_learnings",
    "cross_project_patterns", "correction_history", "semantic_version_learnings",
    "fir_recommendations", "mapping_precedents", "target_mapping_patterns",
    "transformation_patterns", "similar_transformations", "domain_vocabulary",
    "search_evidence",
)
_ID_KEYS = (
    "knowledge_id", "pattern_id", "learning_id", "inference_id", "recommendation_id",
    "correction_id", "transformation_id", "precedent_id", "id", "sttm_id",
)


def content_hash(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _item_id(item: Any) -> str:
    if isinstance(item, dict):
        if isinstance(item.get("pattern"), dict):
            return _item_id(item["pattern"])
        for key in _ID_KEYS:
            if item.get(key) is not None:
                return str(item[key])
    return "content:" + content_hash(item)


def _inventory(payload: dict[str, Any], category: str) -> set[str]:
    learning = (payload.get("context") or {}).get("learning_context") or {}
    return {_item_id(item) for item in learning.get(category) or []}


def _semantic_inventory(context: dict[str, Any]) -> dict[str, dict[str, Any]]:
    inventory: dict[str, dict[str, Any]] = {}
    records = context.get("column_semantic_records") or {}
    def rows(value: Any) -> list[Any]:
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [dict(zip(group["fields"], row)) for group in value.get("record_groups", [value])
                    if "fields" in group for row in group.get("rows", [])]
        return []
    for item in context.get("semantic_context") or []:
        if not isinstance(item, dict):
            continue
        table = item.get("table")
        owner = json.dumps(table, sort_keys=True) if isinstance(table, dict) else str(table)
        model = item.get("semantic_model") or {}
        if not isinstance(model, dict):
            continue
        attributes = model.get("attributes") or []
        for attribute in [*rows(attributes), *rows(model.get("output_columns")), *rows(model.get("column_semantics"))]:
            if not isinstance(attribute, dict):
                continue
            attribute = records.get(attribute.get("semantic_record_id"), attribute)
            name = str(attribute.get("name") or attribute.get("column_name") or "")
            if not name:
                continue
            inventory.setdefault(f"{owner}:{name.upper()}", {}).update(attribute)
    return inventory


def payload_audit(
    prepared: dict[str, Any], text: str, *, stage: str = "normal",
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Report actual JSON fields sent, not counts on the original envelope.

    Hash-only fallback identities are deliberate: raw examples and firm values
    must not be copied into durable job diagnostics or ordinary logs.
    """
    sent = json.loads(text)
    dictionary = sent.get("context_value_dictionary") or []
    sent_context = sent.get("context") or {}
    reference_dictionaries = {
        "source_scope_id": sent_context.get("source_scopes") or {},
        "semantic_record_id": sent_context.get("column_semantic_records") or {},
        "key_contract_id": sent_context.get("key_contracts") or {},
        "relationship_context_id": sent_context.get("relationship_contexts") or {},
        "context_note_id": sent_context.get("context_notes") or {},
        "dependency_context_id": (sent_context.get("learning_context") or {}).get("recipe_dependency_contexts") or {},
    }

    def expand(value: Any, visited: frozenset[str] = frozenset()) -> Any:
        if isinstance(value, dict):
            if set(value) == {"$ctx"}:
                return dictionary[value["$ctx"]]
            for key, items in reference_dictionaries.items():
                identity = value.get(key)
                marker = f"{key}:{identity}"
                if isinstance(identity, str) and identity in items and marker not in visited:
                    resolved = items[identity]
                    if key == "context_note_id":
                        resolved = resolved.get("text")
                    if isinstance(resolved, dict):
                        resolved = {**resolved, **{name: child for name, child in value.items() if name != key}}
                    return expand(resolved, visited | {marker})
            return {key: expand(child, visited) for key, child in value.items()}
        if isinstance(value, list):
            return [expand(child, visited) for child in value]
        return value

    sent = expand(sent)
    context = sent.get("context") or {}
    prepared_context = prepared.get("context") or {}
    learning = prepared_context.get("learning_context") or {}
    retrieval = learning.get("retrieval_diagnostics") or {}
    categories = {}
    for category in EVIDENCE_CATEGORIES:
        retrieved_ids = _inventory(prepared, category)
        sent_ids = _inventory(sent, category)
        excluded_ids = retrieved_ids - sent_ids
        recorded = retrieval.get(category) or {}
        categories[category] = {
            "retrieval_status": recorded.get("status", "available" if retrieved_ids else "unknown"),
            "selected_ids": sorted(retrieved_ids),
            "retrieved_count": len(retrieved_ids),
            "retrieved_ids": sorted(retrieved_ids),
            "sent_count": len(sent_ids),
            "sent_ids": sorted(sent_ids),
            "excluded_ids": sorted(excluded_ids),
            "exclusion_reason": "projection_or_budget" if excluded_ids else None,
        }
    semantics = context.get("semantic_context") or []
    prepared_semantics = _semantic_inventory(prepared_context)
    sent_semantics = _semantic_inventory(context)
    semantic_coverage = []
    for identity, attribute in sorted(prepared_semantics.items()):
        sent_attribute = sent_semantics.get(identity, {})
        fields = {key: value for key, value in attribute.items() if key not in {"name", "column_name"}
                  and value not in (None, "", [], {})}
        missing_fields = []
        for key, value in fields.items():
            # Projection factors identical summary/business meaning/description.
            aliases = ("summary", "description", "business_meaning") if key in {"summary", "description", "business_meaning"} else (key,)
            if not any(sent_attribute.get(alias) == value for alias in aliases):
                missing_fields.append(key)
        semantic_coverage.append({"identity": identity, "prepared_sha256": content_hash(fields),
            "sent_sha256": content_hash({key: sent_attribute.get(key) for key in fields}),
            "sent": bool(sent_attribute), "missing_or_changed_fields": sorted(missing_fields)})
    assets = []
    for item in semantics:
        if not isinstance(item, dict):
            continue
        model = item.get("semantic_model") or {}
        attributes = (model.get("attributes") or []) if isinstance(model, dict) else []
        if isinstance(attributes, dict):
            groups = attributes.get("record_groups", [attributes])
            attributes = [dict(zip(group["fields"], row)) for group in groups for row in group.get("rows", [])]
        records = context.get("column_semantic_records") or {}
        attributes = [records.get(attr.get("semantic_record_id"), attr) for attr in attributes if isinstance(attr, dict)]
        assets.append({
            "table": item.get("table"),
            "side": item.get("side"),
            "sha256": content_hash(model),
            "attribute_names": [attr.get("name") for attr in attributes],
            "attribute_fields": sorted({key for attr in attributes for key in attr}),
        })
    return {
        "audit_version": "1.1",
        "prepared_at": datetime.now(timezone.utc).isoformat(),
        "characters": len(text),
        "bytes": len(text.encode("utf-8")),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "messages_sha256": content_hash(messages) if messages is not None else None,
        "section_sha256": {key: content_hash(value) for key, value in sorted(context.items())},
        "budget_stage": stage,
        "semantic_item_count": len(semantics),
        "target_attribute_count": len((sent.get("data") or {}).get("attributes") or []),
        "prepared_context_hash": prepared_context.get("prepared_context_hash"),
        "semantic_bundle_id": prepared_context.get("semantic_bundle_id"),
        "semantic_bundle_hash": prepared_context.get("semantic_bundle_hash"),
        "relation_graph_hash": content_hash(context.get("relation_graph") or {}),
        "agent_spec_hashes": (prepared.get("meta") or {}).get("agent_spec_hashes") or {},
        "evidence": categories,
        "semantic_assets": assets,
        "semantic_field_coverage": semantic_coverage,
        "context_selection": context.get("context_selection"),
        "search_diagnostics": learning.get("search_diagnostics"),
    }


def attach_citations(audit: dict[str, Any], result: Any) -> None:
    """Keep unrecognized model citations visible rather than treating them as proof."""
    payload = result.model_dump(mode="json") if hasattr(result, "model_dump") else result
    citations: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"used_pattern_ids", "used_learning_ids", "used_inference_ids", "used_recommendation_ids", "learning_evidence"}:
                    citations.update(str(item) for item in child or [])
                else:
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload)
    all_sent: set[str] = set()
    for category in audit["evidence"].values():
        sent_ids = set(category["sent_ids"])
        all_sent.update(sent_ids)
        category["cited_ids"] = sorted(citations & sent_ids)
    audit["unverified_citation_ids"] = sorted(citations - all_sent)