"""Bell recommendations computed on read from learned evidence.

Stored FIR recommendations are produced by the twice-daily batch, so they lag
and can describe an earlier workspace. These items are computed from the
learned patterns and joins at request time, so they are always current and
always about the selected target and sources.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any

from snowflake.snowpark import Session

from app.core.config import Settings
from app.core.relationship_learning import RelationshipLearningService
from app.schema.common import TableRef

logger = logging.getLogger(__name__)

_MAPPING_CHECKPOINTS = {"target_selected", "mapping_ready", "before_auto_map"}
_JOIN_CHECKPOINTS = {"source_set_completed", "join_completed", "mapping_ready", "before_auto_map"}


def _identifier(kind: str, *parts: str) -> str:
    digest = hashlib.sha256("|".join(parts).upper().encode("utf-8")).hexdigest()[:24]
    return f"learned_{kind}_{digest}"


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _table_ref(fqn: str) -> TableRef | None:
    parts = [part.strip().strip('"') for part in fqn.split(".")]
    return TableRef(database=parts[0], schema=parts[1], table=parts[2]) if len(parts) == 3 and all(parts) else None


def _mapping_reuse(session: Session, settings: Settings, target_table: str, checkpoint: str) -> dict[str, Any] | None:
    table = settings.qualify_metadata_object_name("TBL_FIR_TARGET_MAPPING_PATTERNS")
    leaf = target_table.split(".")[-1]
    rows = session.sql(
        f"""
        SELECT UPPER(TARGET_COLUMN) AS TARGET_COLUMN, MAX(SUPPORT_COUNT) AS SUPPORT
        FROM {table}
        WHERE STATUS = 'active'
          AND (UPPER(TARGET_TABLE) = {_quote(target_table)}
               OR UPPER(SPLIT_PART(TARGET_TABLE, '.', -1)) = {_quote(leaf)})
          AND (VALIDATION_STATUS IN ('published', 'validated')
               OR PATTERN_PAYLOAD:provenance:evidence_class::STRING IN (
                   'explicit_user_correction', 'published_mapping', 'validated_mapping'))
        GROUP BY UPPER(TARGET_COLUMN)
        ORDER BY SUPPORT DESC, TARGET_COLUMN
        """
    ).collect()
    columns = [str((row.as_dict() if hasattr(row, "as_dict") else dict(row))["TARGET_COLUMN"]) for row in rows]
    if not columns:
        return None
    count = len(columns)
    noun = "column" if count == 1 else "columns"
    examples = ", ".join(columns[:5]) + (f" and {count - 5} more" if count > 5 else "")
    return {
        "recommendation_id": _identifier("mapping", target_table, *columns),
        "recommendation_type": "learned_mapping_reuse",
        "recommendation_category": "target_context" if checkpoint == "target_selected" else "column_mapping",
        "recommendation_priority": 85,
        "confidence": 0.95,
        "milestone": checkpoint,
        "target_fqn": target_table,
        "display_message": (
            f"{count} {noun} of {leaf} already have published or validated mappings. "
            "Auto-map reuses them directly when their sources are selected."
        ),
        "agent_payload": {
            "title": f"{count} learned {noun} ready to reuse",
            # Own topic and label so dedupe never displaces a stored item.
            "topic": "precedent_corrections",
            "entity_label": f"Learned mappings for {leaf}",
            "reason_now": "Learned from earlier published, validated or corrected mappings of this target.",
        },
        "evidence_summary": f"Learned columns: {examples}.",
        "retrieval_mode": "learned_evidence",
    }


def _learned_joins(session: Session, settings: Settings, selected_tables: list[str], checkpoint: str) -> dict[str, Any] | None:
    tables = [ref for ref in (_table_ref(value) for value in selected_tables) if ref is not None]
    edges = RelationshipLearningService(session, settings).learned_edges(tables)
    if not edges:
        return None
    count = len(edges)
    noun = "join" if count == 1 else "joins"
    examples = "; ".join(
        f"{edge.left_table.table} {edge.join_type} {edge.right_table.table}" for edge in edges[:3]
    )
    return {
        "recommendation_id": _identifier("joins", *sorted(edge.id for edge in edges)),
        "recommendation_type": "learned_join_reuse",
        "recommendation_category": "relationship",
        "recommendation_priority": 80,
        "confidence": max(edge.confidence or 0.0 for edge in edges),
        "milestone": checkpoint,
        "display_message": (
            f"{count} confirmed {noun} between your selected tables. "
            "Open Add Join to reuse them; they appear under AI Recommendations."
        ),
        "agent_payload": {
            "title": f"{count} learned {noun} available",
            "topic": "relationships",
            "entity_label": "Learned joins for selected sources",
            "reason_now": "Confirmed in published mappings, validated SQL uploads or accepted joins.",
        },
        "evidence_summary": f"Learned joins: {examples}.",
        "retrieval_mode": "learned_evidence",
    }


def _dismissed(session: Session, settings: Settings, ids: list[str], user_id: str | None) -> set[str]:
    """Learned items have no stored row, so dismissal is read from outcomes."""
    if not ids or not user_id:
        return set()
    table = settings.qualify_metadata_object_name("TBL_FIR_RECOMMENDATION_OUTCOMES")
    rows = session.sql(
        f"""
        SELECT DISTINCT AGENT_RECOMMENDATION_ID
        FROM {table}
        WHERE AGENT_RECOMMENDATION_ID IN ({", ".join(_quote(value) for value in ids)})
          AND USER_ID = {_quote(user_id)}
          AND OUTCOME_TYPE IN ('rejected', 'corrected')
        """
    ).collect()
    return {str((row.as_dict() if hasattr(row, "as_dict") else dict(row))["AGENT_RECOMMENDATION_ID"]) for row in rows}


def learned_evidence_recommendations(
    session: Session,
    settings: Settings,
    *,
    target_table: str | None,
    selected_tables: list[str],
    checkpoint: str | None,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Fresh recommendations about the current target and sources, never stored."""
    milestone = str(checkpoint or "").strip().lower()
    items: list[dict[str, Any]] = []
    try:
        if target_table and milestone in _MAPPING_CHECKPOINTS:
            item = _mapping_reuse(session, settings, target_table.upper(), milestone)
            if item:
                items.append(item)
        if len(selected_tables) >= 2 and milestone in _JOIN_CHECKPOINTS:
            item = _learned_joins(session, settings, selected_tables, milestone)
            if item:
                items.append(item)
    except Exception:  # The stored recommendations are still returned.
        logger.warning("Could not compute learned-evidence recommendations", exc_info=True)
    if not items:
        return items
    try:
        dismissed = _dismissed(session, settings, [item["recommendation_id"] for item in items], user_id)
    except Exception:
        logger.warning("Could not read learned-recommendation dismissals", exc_info=True)
        dismissed = set()
    return [item for item in items if item["recommendation_id"] not in dismissed]


def evidence_for(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Inline evidence so Explain works without a stored recommendation row."""
    return {
        str(item["recommendation_id"]): [
            {
                "evidence_id": f"{item['recommendation_id']}_summary",
                "source_type": "learned_evidence",
                "title": str(item["agent_payload"]["title"]),
                "summary": str(item["evidence_summary"]),
            }
        ]
        for item in items
    }
