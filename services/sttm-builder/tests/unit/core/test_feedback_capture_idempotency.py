from types import SimpleNamespace

from app.core.conversation_memory import ConversationMemoryService
from app.schema.conversation import FeedbackInput


def test_same_feedback_retry_uses_same_identity_and_merge():
    service = ConversationMemoryService.__new__(ConversationMemoryService)
    statements = []
    service._session = SimpleNamespace(sql=lambda sql, params=None: statements.append(sql) or SimpleNamespace(collect=lambda: []))
    service._settings = SimpleNamespace(snowflake_conversation_feedback_table="FEEDBACK")
    service._qualified_name = lambda _name: "DB.S.FEEDBACK"
    service.ensure_storage_exists = lambda: None
    feedback = FeedbackInput(target_request_id="answer", rating=-1, comment="Wrong owner", snapshot_id="snapshot")
    first = service.record_feedback(request_id="request", conversation_id="conversation", user_id="user", feedback=feedback)
    second = service.record_feedback(request_id="request", conversation_id="conversation", user_id="user", feedback=feedback)
    assert first == second
    assert service.record_feedback(request_id="retry-request", conversation_id="conversation", user_id="user", feedback=feedback) == first
    assert all("MERGE INTO DB.S.FEEDBACK" in sql and "ON target.FEEDBACK_ID = source.FEEDBACK_ID" in sql for sql in statements)
    changed = service.record_feedback(request_id="request", conversation_id="conversation", user_id="user",
        feedback=feedback.model_copy(update={"comment": "Corrected explanation"}))
    assert changed != first
    another_user = service.record_feedback(request_id="request", conversation_id="conversation", user_id="other", feedback=feedback)
    assert another_user != first


def test_feedback_binds_sql_corrections_without_changing_dollar_strings():
    calls = []
    service = ConversationMemoryService.__new__(ConversationMemoryService)
    service._session = SimpleNamespace(sql=lambda sql, params=None: calls.append((sql, params)) or SimpleNamespace(collect=lambda: []))
    service._settings = SimpleNamespace(snowflake_conversation_feedback_table="FEEDBACK")
    service._qualified_name = lambda name: "DB.S.FEEDBACK"
    service.ensure_storage_exists = lambda: None
    sql = "SELECT $$a  b$$ AS VALUE"
    service.record_feedback(request_id="request", conversation_id="conversation", user_id="user",
        feedback=FeedbackInput(comment="O'Brien", correction_payload={"sql": sql}))
    import json
    statement, params = calls[0]
    assert sql not in statement
    assert json.loads(params[-1])["sql"] == sql
    assert params[9] == "O'Brien"