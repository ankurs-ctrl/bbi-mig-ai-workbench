from unittest.mock import MagicMock, create_autospec

import pytest

from app.core.config import Settings
from app.core.conversation_memory import ConversationMemoryService
from app.core.learning_retrieval import LearningRetrievalService


def _service():
    session = MagicMock()
    session.sql.return_value.collect.return_value = []
    settings = Settings(SNOWFLAKE_DATABASE="DB", SNOWFLAKE_SCHEMA="META")
    return LearningRetrievalService(session, settings), session


def test_semantic_learning_query_uses_real_storage_columns_and_explicit_scope():
    service, session = _service()
    session.sql.return_value.collect.return_value = [{
        "LEARNING_ID": "semantic-1", "LEARNING_TYPE": "column_disambiguation",
        "SUMMARY": "Display name", "CONFIDENCE": 0.0, "APPLIES_TO": '["NAME"]',
        "CORRECT_INTERPRETATION": None, "INCORRECT_INTERPRETATION": None,
    }]
    result, diagnostic = service._retrieve_audited("_get_semantic_learnings", (["NAME"],), {
        "project_id": "firm'a", "target_table": "DB.TGT.HOUSEHOLD", "context_key": "context-a",
    }, False)
    assert diagnostic["status"] == "available"
    assert result[0].confidence == 0.0
    assert result[0].applies_to == ["NAME"]
    query = session.sql.call_args.args[0]
    assert "WHERE STATUS" not in query
    assert "ATTRIBUTES:status::STRING" in query
    assert "ATTRIBUTES:project_id::STRING = 'firm''a'" in query
    assert "ATTRIBUTES:context_key::STRING = 'context-a'" in query
    assert "IN ('client', 'global')" in query
    assert "REJECTED" in query and "superseded_by" in query
    assert "'DB.TGT.HOUSEHOLD.NAME'" in query
    assert "SELECT DISTINCT" in query and "OUTER => TRUE" in query
    assert "EXISTS (" not in query


def test_semantic_learning_database_failure_is_not_no_match():
    service, session = _service()
    session.sql.side_effect = RuntimeError("private database details")
    result, diagnostic = service._retrieve_audited("_get_semantic_learnings", (["NAME"],), {
        "project_id": "firm-a", "target_table": "DB.TGT.HOUSEHOLD",
    }, False)
    assert result == []
    assert diagnostic["status"] == "error"
    assert diagnostic["error_types"] == ["RuntimeError"]
    assert "private" not in str(diagnostic)


def test_stored_intent_uses_exact_context_and_top_level_fields():
    service, session = _service()
    service._get_or_infer_mapping_intent("firm-a", "DB.TGT.HOUSEHOLD", [], None)
    session.sql.assert_not_called()
    service._get_or_infer_mapping_intent("firm-a", "DB.TGT.HOUSEHOLD", [], None, context_key="ctx-a")
    query = session.sql.call_args.args[0]
    assert "WHERE CONTEXT_KEY = 'ctx-a'" in query
    assert "WHERE PROJECT_ID" not in query
    assert "COALESCE(LIFECYCLE" in query and "COALESCE(DOMAIN_HINTS" in query


@pytest.mark.parametrize("agent_type", ["SOURCE_MAPPING", "TRANSFORMATION_RULE"])
def test_scoped_agent_learning_order_uses_created_at(agent_type):
    service, session = _service()
    service._agent_learning_service.get_scoped_mapping_learnings(
        agent_type=agent_type, project_id="firm-a", target_table="DB.TGT.HOUSEHOLD", target_columns=["NAME"],
    )
    query = session.sql.call_args.args[0]
    assert "ORDER BY CONFIDENCE DESC, CREATED_AT DESC" in query
    assert "UPDATED_AT" not in query
    assert "SUPERSEDED_BY IS NULL" in query


@pytest.mark.parametrize("action", ["create_semantic_learning", "create_global_semantic_learning"])
def test_semantic_learning_producer_matches_real_method_signature(action):
    service = ConversationMemoryService.__new__(ConversationMemoryService)
    service.upsert_semantic_learning = create_autospec(service.upsert_semantic_learning)
    service._execute_recommendation_action(
        {"action_type": action, "params": {"learning_type": "column_disambiguation", "applies_to": ["NAME"]}},
        {"project_id": "firm-a", "context_key": "ctx-a", "target_table": "DB.TGT.HOUSEHOLD"}, "user-a",
    )
    call = service.upsert_semantic_learning.call_args.kwargs
    assert call["source"] == "template"
    assert call["attributes"]["status"] == "active"
    assert "status" not in call
    if action == "create_semantic_learning":
        assert call["attributes"]["project_id"] == "firm-a"
        assert call["attributes"]["context_key"] == "ctx-a"
    else:
        assert call["attributes"]["scope"] == "global"