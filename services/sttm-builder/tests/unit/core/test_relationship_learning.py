"""Joins a user confirmed come back as Add Join recommendations."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.core.config import Settings
from app.core.relationship_learning import (
    RelationshipLearningService,
    _STORAGE_READY,
    canonical_edge,
)
from app.core.sql_parser import parse_sql_document
from app.core.table_selection import TableSelectionService
from app.schema.common import TableRef
from app.schema.table_selection import RelationshipColumnMapping, RelationshipItem


def test_edge_identity_ignores_orientation_and_flips_outer_joins() -> None:
    forward = canonical_edge(
        "DB.SRC.CLIENT", "DB.SRC.ADDRESS",
        [{"left_column": "c.ID", "right_column": "a.CLIENT_ID"}], "LEFT JOIN",
    )
    backward = canonical_edge(
        {"database": "DB", "schema": "SRC", "table": "ADDRESS"},
        {"database": "db", "schema": "src", "table": "client"},
        [{"left_column": "CLIENT_ID", "right_column": "ID"}], "RIGHT",
    )

    assert forward and backward
    assert forward["edge_key"] == backward["edge_key"]
    assert forward["left_table"] == "DB.SRC.ADDRESS"
    assert forward["join_type"] == backward["join_type"] == "RIGHT"
    assert canonical_edge("CTE_X", "DB.SRC.CLIENT", [{"left_column": "A", "right_column": "B"}]) is None


def test_join_identity_retains_type_and_asymmetric_operator():
    conditions = [{"left_column": "ID", "right_column": "ID", "operator": ">"}]
    forward = canonical_edge("D.S.Z", "D.S.A", conditions, "LEFT")
    assert forward["conditions"][0]["operator"] == "<"
    assert forward["join_type"] == "RIGHT"
    assert forward["edge_key"] != canonical_edge("D.S.Z", "D.S.A", conditions, "INNER")["edge_key"]


def test_and_connector_keeps_learned_identity_and_or_does_not() -> None:
    plain = canonical_edge(
        "DB.SRC.CLIENT", "DB.SRC.ADDRESS",
        [{"left_column": "ID", "right_column": "CLIENT_ID"}, {"left_column": "CODE", "right_column": "CODE"}],
        "INNER",
    )
    explicit_and = canonical_edge(
        "DB.SRC.CLIENT", "DB.SRC.ADDRESS",
        [
            {"left_column": "ID", "right_column": "CLIENT_ID", "connector": "AND"},
            {"left_column": "CODE", "right_column": "CODE", "connector": "AND"},
        ],
        "INNER",
    )
    mixed = canonical_edge(
        "DB.SRC.CLIENT", "DB.SRC.ADDRESS",
        [
            {"left_column": "ID", "right_column": "CLIENT_ID", "connector": "AND"},
            {"left_column": "CODE", "right_column": "CODE", "connector": "OR"},
        ],
        "INNER",
    )

    assert plain and explicit_and and mixed
    assert plain["edge_key"] == explicit_and["edge_key"]
    assert "connector" not in plain["conditions"][0]
    assert mixed["edge_key"] != plain["edge_key"]
    assert mixed["conditions"][1]["connector"] == "OR"


class _Session:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[str] = []

    def sql(self, statement: str):
        self.statements.append(statement)
        rows = self.rows if "SELECT EDGE_KEY" in statement else []
        return SimpleNamespace(collect=lambda: [SimpleNamespace(as_dict=lambda v=v: v) for v in rows])


def test_record_counts_one_mapping_once_and_keeps_independent_support() -> None:
    _STORAGE_READY.clear()
    session = _Session()
    store = RelationshipLearningService(session, Settings())  # type: ignore[arg-type]

    count = store.record(
        [{
            "left_table": {"database": "DB", "schema": "SRC", "table": "CLIENT"},
            "right_table": {"database": "DB", "schema": "SRC", "table": "ADDRESS"},
            "join_type": "LEFT",
            "conditions": [{"left_column": "ID", "right_column": "CLIENT_ID"}],
        }],
        evidence_class="published_mapping",
        support_key="sttm:8101",
    )

    merge = next(item for item in session.statements if "MERGE INTO" in item)
    assert count == 1
    assert "WHEN MATCHED AND NOT ARRAY_CONTAINS(source.SUPPORT_KEY::VARIANT" in merge
    assert "'sttm:8101' AS SUPPORT_KEY" in merge
    # A published join starts at 0.95 with its mapping as the first support.
    assert "ARRAY_CONSTRUCT(source.SUPPORT_KEY), 1, 0, 0.95," in merge


def test_learned_edges_become_recommendations_with_evidence() -> None:
    _STORAGE_READY.clear()
    session = _Session([{
        "EDGE_KEY": "edge_" + "a" * 40,
        "LEFT_TABLE": "DB.SRC.ADDRESS",
        "RIGHT_TABLE": "DB.SRC.CLIENT",
        "JOIN_TYPE": "RIGHT",
        "CONDITIONS": json.dumps([{"left_column": "CLIENT_ID", "right_column": "ID", "operator": "="}]),
        "EVIDENCE_CLASS": "published_mapping",
        "SUPPORT_COUNT": 3,
        "REJECT_COUNT": 1,
        "CONFIDENCE": 0.97,
    }])
    store = RelationshipLearningService(session, Settings())  # type: ignore[arg-type]

    [item] = store.learned_edges([
        TableRef(database="DB", schema="SRC", table="CLIENT"),
        TableRef(database="DB", schema="SRC", table="ADDRESS"),
    ])

    assert item.source == "LEARNED"
    assert item.review_required is True
    assert item.confidence == 0.82  # one rejection costs 0.15
    assert item.review_reason == "Used in 3 mappings (published mapping)."
    assert item.evidence["learned"]["support_count"] == 3


def test_discovery_reinforces_a_matching_semantic_join(monkeypatch) -> None:
    settings = MagicMock()
    settings.table_selection_cache_seconds = 60
    settings.table_selection_stale_if_error_seconds = 60
    service = TableSelectionService(MagicMock(session=MagicMock()), settings)
    semantic = RelationshipItem(
        id="sv", left_table=TableRef(database="DB", schema="SRC", table="CLIENT"),
        right_table=TableRef(database="DB", schema="SRC", table="ADDRESS"), join_type="LEFT",
        conditions=[RelationshipColumnMapping(left_column="ID", right_column="CLIENT_ID")],
        source="SEMANTIC_VIEW", review_required=True, confidence=0.6, review_reason="Semantic match.",
    )
    learned = semantic.model_copy(update={
        "id": "learned_x", "source": "LEARNED", "confidence": 0.96,
        "review_reason": "Used in 2 mappings (published mapping).",
        "evidence": {"learned": {"support_count": 2}},
    })
    monkeypatch.setattr(
        "app.core.relationship_learning.RelationshipLearningService.learned_edges",
        lambda self, tables: [learned],
    )

    result = service._with_learned_relationships([], [semantic])

    assert len(result) == 1
    assert result[0].id == "sv"
    assert result[0].confidence == 0.96
    assert result[0].evidence == {"learned": {"support_count": 2}}
    assert "Used in 2 mappings" in (result[0].review_reason or "")


def test_bare_join_in_uploaded_sql_is_an_inner_join() -> None:
    parsed = parse_sql_document(
        "SELECT c.ID FROM DB.SRC.CLIENT c JOIN DB.SRC.ADDRESS a ON a.CLIENT_ID = c.ID"
    )

    assert [join.join_type for join in parsed.join_patterns] == ["INNER JOIN"]
