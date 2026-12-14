from unittest.mock import MagicMock

import pytest

from app.core import learned_recommendations as module
from app.core.learned_recommendations import evidence_for, learned_evidence_recommendations
from app.routers.notifications import _apply_checkpoint_policy, _format_recommendations
from app.schema.common import TableRef
from app.schema.table_selection import RelationshipColumnMapping, RelationshipItem


class _Row(dict):
    def as_dict(self):
        return dict(self)


def _session(rows):
    session = MagicMock()
    session.sql.return_value.collect.return_value = rows
    return session


def _settings():
    settings = MagicMock()
    settings.qualify_metadata_object_name.side_effect = lambda name: f"DB.META.{name}"
    return settings


def _edge(confidence=0.9):
    return RelationshipItem(
        id="learned-1",
        left_table=TableRef(database="DB", schema="SRC", table="CUSTOMER"),
        right_table=TableRef(database="DB", schema="SRC", table="ORDERS"),
        join_type="LEFT",
        conditions=[RelationshipColumnMapping(left_column="ID", right_column="CUSTOMER_ID")],
        source="LEARNED",
        locked=False,
        review_required=True,
        confidence=confidence,
    )


@pytest.fixture
def no_edges(monkeypatch):
    monkeypatch.setattr(module.RelationshipLearningService, "learned_edges", lambda self, tables: [])


def test_mapping_reuse_item_is_scoped_to_the_target(no_edges) -> None:
    session = _session([_Row(TARGET_COLUMN="CUSTOMER_ID", SUPPORT=3), _Row(TARGET_COLUMN="NAME", SUPPORT=1)])

    items = learned_evidence_recommendations(
        session, _settings(), target_table="db.tgt.dim_customer", selected_tables=[], checkpoint="target_selected"
    )

    assert len(items) == 1
    item = items[0]
    assert item["recommendation_type"] == "learned_mapping_reuse"
    assert item["recommendation_category"] == "target_context"
    assert item["target_fqn"] == "DB.TGT.DIM_CUSTOMER"
    assert item["display_message"].startswith("2 columns of DIM_CUSTOMER")
    sql = session.sql.call_args.args[0]
    assert "UPPER(TARGET_TABLE) = 'DB.TGT.DIM_CUSTOMER'" in sql
    assert "STATUS = 'active'" in sql
    assert "'explicit_user_correction'" in sql


def test_mapping_reuse_uses_column_mapping_category_after_target_step(no_edges) -> None:
    items = learned_evidence_recommendations(
        _session([_Row(TARGET_COLUMN="ID", SUPPORT=1)]),
        _settings(),
        target_table="DB.TGT.T",
        selected_tables=[],
        checkpoint="before_auto_map",
    )
    assert items[0]["recommendation_category"] == "column_mapping"
    assert items[0]["display_message"].startswith("1 column of T")


def test_no_mapping_item_without_learned_columns_or_outside_checkpoint(no_edges) -> None:
    assert learned_evidence_recommendations(
        _session([]), _settings(), target_table="DB.TGT.T", selected_tables=[], checkpoint="target_selected"
    ) == []
    session = _session([_Row(TARGET_COLUMN="ID", SUPPORT=1)])
    assert learned_evidence_recommendations(
        session, _settings(), target_table="DB.TGT.T", selected_tables=[], checkpoint="before_publish"
    ) == []
    session.sql.assert_not_called()


def test_learned_join_item_needs_two_sources(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(
        module.RelationshipLearningService,
        "learned_edges",
        lambda self, tables: calls.append(tables) or [_edge(0.92)],
    )

    single = learned_evidence_recommendations(
        _session([]), _settings(), target_table=None, selected_tables=["DB.SRC.CUSTOMER"], checkpoint="join_completed"
    )
    assert single == [] and calls == []

    items = learned_evidence_recommendations(
        _session([]),
        _settings(),
        target_table=None,
        selected_tables=["DB.SRC.CUSTOMER", "DB.SRC.ORDERS"],
        checkpoint="source_set_completed",
    )
    assert len(items) == 1
    assert items[0]["recommendation_category"] == "relationship"
    assert items[0]["confidence"] == 0.92
    assert "CUSTOMER LEFT ORDERS" in items[0]["evidence_summary"]
    assert [ref.table for ref in calls[0]] == ["CUSTOMER", "ORDERS"]


def test_failures_never_break_stored_recommendations(monkeypatch) -> None:
    session = MagicMock()
    session.sql.side_effect = RuntimeError("boom")
    assert learned_evidence_recommendations(
        session, _settings(), target_table="DB.TGT.T", selected_tables=[], checkpoint="target_selected"
    ) == []


def test_dismissed_learned_item_stays_hidden_for_that_user(no_edges) -> None:
    first = learned_evidence_recommendations(
        _session([_Row(TARGET_COLUMN="ID", SUPPORT=1)]), _settings(),
        target_table="DB.TGT.T", selected_tables=[], checkpoint="target_selected",
    )
    rec_id = first[0]["recommendation_id"]
    session = MagicMock()
    session.sql.return_value.collect.side_effect = [
        [_Row(TARGET_COLUMN="ID", SUPPORT=1)],
        [_Row(AGENT_RECOMMENDATION_ID=rec_id)],
    ]

    items = learned_evidence_recommendations(
        session, _settings(), target_table="DB.TGT.T", selected_tables=[],
        checkpoint="target_selected", user_id="ALICE",
    )

    assert items == []
    dismissal_sql = session.sql.call_args_list[1].args[0]
    assert "USER_ID = 'ALICE'" in dismissal_sql
    assert "OUTCOME_TYPE IN ('rejected', 'corrected')" in dismissal_sql


def test_new_learned_columns_produce_a_new_identity(no_edges) -> None:
    def rec_id(rows):
        return learned_evidence_recommendations(
            _session(rows), _settings(), target_table="DB.TGT.T", selected_tables=[], checkpoint="target_selected"
        )[0]["recommendation_id"]

    assert rec_id([_Row(TARGET_COLUMN="ID", SUPPORT=1)]) != rec_id(
        [_Row(TARGET_COLUMN="ID", SUPPORT=1), _Row(TARGET_COLUMN="NAME", SUPPORT=1)]
    )


def test_learned_items_survive_formatting_and_checkpoint_policy(no_edges) -> None:
    learned = learned_evidence_recommendations(
        _session([_Row(TARGET_COLUMN="ID", SUPPORT=1)]),
        _settings(),
        target_table="DB.TGT.T",
        selected_tables=[],
        checkpoint="target_selected",
    )
    stored = {
        "recommendation_id": "stored-1",
        "milestone": "target_selected",
        "recommendation_category": "target_context",
        "recommendation_type": "project_context",
        "agent_payload": {"entity_label": "T", "title": "Target meaning"},
        "confidence": 0.99,
    }
    items = _format_recommendations([*learned, stored], evidence_for(learned))
    items, _ = _apply_checkpoint_policy(
        items,
        {
            "eligible_goals": [],
            "recommendation_categories": ["target_context", "source_discovery", "derived_source"],
            "max_inline_items": 8,
            "max_interruptive_questions": 1,
            "display_surfaces": ["inline"],
        },
        8,
    )

    by_id = {item["recommendation_id"]: item for item in items}
    assert "stored-1" in by_id
    learned_item = by_id[learned[0]["recommendation_id"]]
    assert learned_item["evidence"][0]["source_type"] == "learned_evidence"
    assert learned_item["title"] == "1 learned column ready to reuse"
