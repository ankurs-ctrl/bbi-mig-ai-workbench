"""Joins learned from published mappings, validated SQL and user reviews.

Add Join recommendations previously came only from semantic views and foreign
keys, so a join a user had already published or uploaded in validated SQL was
never suggested again. Each distinct edge (two tables plus their column
pairs, in either orientation) is stored once; independent mappings or assets
that use it raise its confidence, and rejections lower it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from typing import Any, Iterable

from snowflake.snowpark import Session

from app.core.config import Settings
from app.core.join_connector import join_connector
from app.schema.common import TableRef
from app.schema.table_selection import RelationshipColumnMapping, RelationshipItem

logger = logging.getLogger(__name__)

# Starting confidence by how the join was confirmed.
EVIDENCE_CONFIDENCE = {
    "published_mapping": 0.95,
    "validated_sql": 0.92,
    "accepted_review": 0.9,
}
_EVIDENCE_LABEL = {
    "published_mapping": "published mapping",
    "validated_sql": "validated SQL upload",
    "accepted_review": "accepted join",
}
_INDEPENDENT_SUPPORT_STEP = 0.01
_CONFIDENCE_CAP = 0.99
_REJECTION_PENALTY = 0.15
_STORAGE_READY: dict[str, bool] = {}
_STORAGE_LOCK = threading.Lock()
_FLIP_JOIN = {"LEFT": "RIGHT", "RIGHT": "LEFT"}
_FLIP_OPERATOR = {"=": "=", "!=": "!=", "<>": "<>", "<": ">", ">": "<", "<=": ">=", ">=": "<="}


def _fqn(value: Any) -> str:
    if isinstance(value, TableRef):
        return value.qualified_name.upper()
    if isinstance(value, dict):
        parts = [value.get("database"), value.get("schema"), value.get("table") or value.get("name")]
        return ".".join(str(part).strip().strip('"') for part in parts if part).upper()
    return ".".join(part.strip().strip('"') for part in str(value or "").split(".") if part.strip()).upper()


def _column(value: Any) -> str:
    return str(value or "").split(".")[-1].strip().strip('"').upper()


def normalize_join_type(value: Any) -> str:
    token = re.sub(r"\s+", " ", str(value or "").upper().replace("JOIN", "")).strip()
    token = token.replace("OUTER", "").strip()
    return token if token in {"LEFT", "RIGHT", "FULL", "INNER"} else "INNER"


def canonical_edge(
    left_table: Any,
    right_table: Any,
    conditions: Iterable[dict[str, Any]],
    join_type: Any = "INNER",
) -> dict[str, Any] | None:
    """One orientation-independent identity for a join between two tables."""
    left, right = _fqn(left_table), _fqn(right_table)
    sequenced = [
        (
            _column(item.get("left_column")),
            _column(item.get("right_column")),
            str(item.get("operator") or "="),
            join_connector(item.get("connector"), applies=True),
        )
        for item in conditions
        if isinstance(item, dict)
    ]
    if any(item[2] not in _FLIP_OPERATOR for item in sequenced):
        return None
    sequenced = [item for item in sequenced if item[0] and item[1]]
    if left.count(".") != 2 or right.count(".") != 2 or left == right or not sequenced:
        return None
    kind = normalize_join_type(join_type)
    if right < left:
        left, right = right, left
        sequenced = [
            (right_column, left_column, _FLIP_OPERATOR[operator], connector)
            for left_column, right_column, operator, connector in sequenced
        ]
        kind = _FLIP_JOIN.get(kind, kind)
    has_or = any(item[3] == "OR" for index, item in enumerate(sequenced) if index > 0)
    if not has_or:
        pairs = sorted({(left_column, right_column, operator) for left_column, right_column, operator, _connector in sequenced})
        key_payload = {"left": left, "right": right, "pairs": pairs, "join_type": kind}
        stored = [
            {"left_column": left_column, "right_column": right_column, "operator": operator}
            for left_column, right_column, operator in pairs
        ]
    else:
        stored = [
            {
                "left_column": left_column,
                "right_column": right_column,
                "operator": operator,
                "connector": "OR" if index > 0 and connector == "OR" else "AND",
            }
            for index, (left_column, right_column, operator, connector) in enumerate(sequenced)
        ]
        key_payload = {"left": left, "right": right, "pairs": stored, "join_type": kind}
    key = hashlib.sha256(json.dumps(key_payload).encode("utf-8")).hexdigest()[:40]
    return {
        "edge_key": f"edge_{key}",
        "left_table": left,
        "right_table": right,
        "join_type": kind,
        "conditions": stored,
    }


def _table_ref(fqn: str) -> TableRef:
    database, schema, table = fqn.split(".")
    return TableRef(database=database, schema=schema, table=table)


class RelationshipLearningService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._session = session
        self._table = settings.qualify_metadata_object_name("TBL_FIR_RELATIONSHIP_LEARNINGS")

    @staticmethod
    def _quote(value: Any) -> str:
        return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"

    def _ensure_storage(self) -> bool:
        with _STORAGE_LOCK:
            if self._table in _STORAGE_READY:
                return _STORAGE_READY[self._table]
        try:
            self._session.sql(
                f"""
                CREATE TABLE IF NOT EXISTS {self._table} (
                    EDGE_KEY STRING NOT NULL,
                    LEFT_TABLE STRING NOT NULL,
                    RIGHT_TABLE STRING NOT NULL,
                    JOIN_TYPE STRING,
                    CONDITIONS VARIANT,
                    EVIDENCE_CLASS STRING,
                    SUPPORT_KEYS ARRAY,
                    SUPPORT_COUNT NUMBER DEFAULT 0,
                    REJECT_COUNT NUMBER DEFAULT 0,
                    CONFIDENCE FLOAT,
                    CREATED_AT TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(),
                    UPDATED_AT TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
                )
                """
            ).collect()
            ready = True
        except Exception as exc:  # The store is additive; Add Join keeps working.
            logger.warning("Relationship learning storage unavailable: %s", exc)
            ready = False
        with _STORAGE_LOCK:
            _STORAGE_READY[self._table] = ready
        return ready

    def record(
        self,
        edges: Iterable[dict[str, Any]],
        *,
        evidence_class: str,
        support_key: str,
        strict: bool = False,
    ) -> int:
        """Record confirmed joins. Repeats from the same evidence are not new support."""
        base = EVIDENCE_CONFIDENCE[evidence_class]
        rows: dict[str, dict[str, Any]] = {}
        for edge in edges:
            if any(edge.get(key) for key in ("sql_predicate", "additional_predicate", "predicate")):
                # Complete predicates remain in published recipes/agent learning.
                # Never advertise their equality subset as the complete join.
                continue
            canonical = canonical_edge(
                edge.get("left_table"), edge.get("right_table"),
                edge.get("conditions") or [], edge.get("join_type"),
            )
            if canonical is not None:
                rows[canonical["edge_key"]] = canonical
        if not rows or not support_key:
            return 0
        if not self._ensure_storage():
            if strict:
                raise RuntimeError("Relationship learning storage is unavailable.")
            return 0
        payload = json.dumps(list(rows.values()))
        independent = "NOT ARRAY_CONTAINS(source.SUPPORT_KEY::VARIANT, COALESCE(target.SUPPORT_KEYS, ARRAY_CONSTRUCT()))"
        self._session.sql(
            f"""
            MERGE INTO {self._table} target
            USING (
                SELECT f.value:edge_key::STRING AS EDGE_KEY,
                       f.value:left_table::STRING AS LEFT_TABLE,
                       f.value:right_table::STRING AS RIGHT_TABLE,
                       f.value:join_type::STRING AS JOIN_TYPE,
                       f.value:conditions AS CONDITIONS,
                       {self._quote(support_key)} AS SUPPORT_KEY
                FROM TABLE(FLATTEN(INPUT => PARSE_JSON({self._quote(payload)}))) f
            ) source
            ON target.EDGE_KEY = source.EDGE_KEY
            WHEN MATCHED AND {independent} THEN UPDATE SET
                SUPPORT_KEYS = ARRAY_APPEND(COALESCE(target.SUPPORT_KEYS, ARRAY_CONSTRUCT()), source.SUPPORT_KEY),
                SUPPORT_COUNT = target.SUPPORT_COUNT + 1,
                CONFIDENCE = LEAST(
                    {_CONFIDENCE_CAP},
                    GREATEST(target.CONFIDENCE, {base}) + {_INDEPENDENT_SUPPORT_STEP}
                ),
                EVIDENCE_CLASS = IFF({base} >= target.CONFIDENCE, {self._quote(evidence_class)}, target.EVIDENCE_CLASS),
                JOIN_TYPE = source.JOIN_TYPE,
                UPDATED_AT = CURRENT_TIMESTAMP()
            WHEN NOT MATCHED THEN INSERT (
                EDGE_KEY, LEFT_TABLE, RIGHT_TABLE, JOIN_TYPE, CONDITIONS, EVIDENCE_CLASS,
                SUPPORT_KEYS, SUPPORT_COUNT, REJECT_COUNT, CONFIDENCE, CREATED_AT, UPDATED_AT
            ) VALUES (
                source.EDGE_KEY, source.LEFT_TABLE, source.RIGHT_TABLE, source.JOIN_TYPE,
                source.CONDITIONS, {self._quote(evidence_class)},
                ARRAY_CONSTRUCT(source.SUPPORT_KEY), 1, 0, {base},
                CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP()
            )
            """
        ).collect()
        from app.core.table_selection import invalidate_relationship_cache

        invalidate_relationship_cache()
        return len(rows)

    def record_rejection(self, edge: dict[str, Any]) -> bool:
        canonical = canonical_edge(
            edge.get("left_table"), edge.get("right_table"),
            edge.get("conditions") or [], edge.get("join_type"),
        )
        if canonical is None or not self._ensure_storage():
            return False
        self._session.sql(
            f"""
            UPDATE {self._table}
            SET REJECT_COUNT = REJECT_COUNT + 1, UPDATED_AT = CURRENT_TIMESTAMP()
            WHERE EDGE_KEY = {self._quote(canonical["edge_key"])}
            """
        ).collect()
        from app.core.table_selection import invalidate_relationship_cache

        invalidate_relationship_cache()
        return True

    def learned_edges(self, tables: list[TableRef]) -> list[RelationshipItem]:
        selected = sorted({table.qualified_name.upper() for table in tables})
        if len(selected) < 2 or not self._ensure_storage():
            return []
        names = ", ".join(self._quote(name) for name in selected)
        try:
            rows = self._session.sql(
                f"""
                SELECT EDGE_KEY, LEFT_TABLE, RIGHT_TABLE, JOIN_TYPE, CONDITIONS,
                       EVIDENCE_CLASS, SUPPORT_COUNT, REJECT_COUNT, CONFIDENCE
                FROM {self._table}
                WHERE UPPER(LEFT_TABLE) IN ({names})
                  AND UPPER(RIGHT_TABLE) IN ({names})
                  AND REJECT_COUNT < SUPPORT_COUNT
                """
            ).collect()
        except Exception as exc:
            logger.warning("Could not read learned relationships: %s", exc)
            return []
        items: list[RelationshipItem] = []
        for row in rows:
            data = row.as_dict() if hasattr(row, "as_dict") else dict(row)
            conditions = data.get("CONDITIONS")
            if isinstance(conditions, str):
                conditions = json.loads(conditions)
            support = int(data.get("SUPPORT_COUNT") or 0)
            rejected = int(data.get("REJECT_COUNT") or 0)
            confidence = max(
                0.0,
                float(data.get("CONFIDENCE") or 0.0) - _REJECTION_PENALTY * rejected,
            )
            evidence_class = str(data.get("EVIDENCE_CLASS") or "")
            label = _EVIDENCE_LABEL.get(evidence_class, "confirmed join")
            uses = "mapping" if support == 1 else "mappings"
            items.append(
                RelationshipItem(
                    id=f"learned_{str(data['EDGE_KEY'])[5:29]}",
                    left_table=_table_ref(str(data["LEFT_TABLE"])),
                    right_table=_table_ref(str(data["RIGHT_TABLE"])),
                    join_type=str(data.get("JOIN_TYPE") or "INNER"),
                    conditions=[RelationshipColumnMapping(**item) for item in conditions or []],
                    source="LEARNED",
                    locked=False,
                    review_required=True,
                    confidence=round(confidence, 3),
                    review_reason=f"Used in {support} {uses} ({label}).",
                    evidence={
                        "learned": {
                            "edge_key": data["EDGE_KEY"],
                            "evidence_class": evidence_class,
                            "support_count": support,
                            "reject_count": rejected,
                        }
                    },
                )
            )
        return items
