import json
import logging
from types import SimpleNamespace

import pytest

from app.core.cortex_completion import (
    CortexCompletionUnavailable, StructuredCompletionError, complete_structured, complete_text,
)


FORMAT = {"type": "json", "schema": {"type": "object", "properties": {
    "label": {"type": "string", "enum": ["ok"]}, "confidence": {"type": "number"},
    "items": {"type": "array", "items": {"type": "string"}},
}, "required": ["label", "confidence"], "additionalProperties": False}}
ANSWER = {"label": "ok", "confidence": 0.8, "items": []}


class StructuredSession:
    def __init__(self, response=ANSWER):
        self.response, self.calls, self.collections = response, [], []
        self.cancelled = False

    def sql(self, query, params):
        self.calls.append((query, params))
        return self

    def collect(self, **kwargs):
        self.collections.append(kwargs)
        if isinstance(self.response, Exception):
            raise self.response
        return self if kwargs.get("block") is False else [(self.response,)]

    def is_done(self):
        return True

    def result(self):
        return [(self.response,)]

    def cancel(self):
        self.cancelled = True


def structured(session, **kwargs):
    return complete_structured(session, **{
        "model": " model ", "prompt": "untrusted ' \\ $$ ? ; DROP TABLE X",
        "response_format": FORMAT, "timeout_seconds": 7, **kwargs,
    })


@pytest.mark.parametrize("response", [ANSWER, json.dumps(ANSWER)])
def test_structured_typed_binds_constant_schema_and_timeout(response):
    session = StructuredSession(response)
    assert structured(session) == ANSWER
    query, params = session.calls[0]
    assert query.count("CAST(? AS VARCHAR)") == 2
    assert params[0] == "model" and "DROP TABLE" in params[1]
    assert "DROP TABLE" not in query and len(params) == 2
    assert "response_format => PARSE_JSON('" in query
    assert session.collections == [{"statement_params": {"STATEMENT_TIMEOUT_IN_SECONDS": "7"}}]


def test_schema_escaping_roundtrips_as_one_snowflake_literal():
    from sqlglot import exp, parse_one
    schema = json.loads(json.dumps(FORMAT))
    schema["schema"]["description"] = "quote ' backslash \\ $$ ; SELECT secret --\n"
    session = StructuredSession()
    structured(session, response_format=schema)
    tree = parse_one(session.calls[0][0], dialect="snowflake")
    literals = [node.this for node in tree.find_all(exp.Literal) if node.is_string]
    assert len(literals) == 1
    assert json.loads(literals[0]) == schema


@pytest.mark.parametrize("value", [None, [], {}, '```json\n{}\n```', '{',
    '{"label":"ok","label":"ok","confidence":1}',
    '{"label":"ok","confidence":NaN}', '{"label":"ok","confidence":1e999}',
    {"label": "bad", "confidence": 1}, {"label": "ok", "confidence": True},
    {"label": "ok", "confidence": "0.8"}, {**ANSWER, "items": "wrong"},
    {**ANSWER, "items": [1]}, {**ANSWER, "extra": "secret"},
])
def test_invalid_structured_output_fails_closed_without_retry(value):
    session = StructuredSession(value)
    with pytest.raises(StructuredCompletionError):
        structured(session)
    assert len(session.calls) == 1


@pytest.mark.parametrize("kwargs", [{"model": " "}, {"prompt": ""}, {"timeout_seconds": 0},
    {"timeout_seconds": -1}, {"timeout_seconds": 1801}, {"response_format": {}},
    {"response_format": {"type": "json", "schema": {"type": "array", "items": {"type": "string"}}}},
    {"response_format": {"type": "json", "schema": {"type": "object", "$ref": "https://example.com"}}},
])
def test_invalid_request_never_consumes_budget_or_dispatches(kwargs):
    session, reservations = StructuredSession(), []
    with pytest.raises(StructuredCompletionError):
        structured(session, before_call=lambda: reservations.append(True), **kwargs)
    assert not session.calls and not reservations


def test_provider_failure_safe_codes_and_final_latency(caplog, monkeypatch):
    import app.core.cortex_completion as module
    secret = "SECRET_TOKEN full private prompt"
    cause = RuntimeError(secret)
    cause.errno, cause.sqlstate, cause.sfqid = 2139, "42601", "query-id-123"
    error = RuntimeError(secret)
    error.__cause__ = cause
    session = StructuredSession(error)
    ticks = iter([10.0, 10.25])
    monkeypatch.setattr(module.time, "perf_counter", lambda: next(ticks))
    with caplog.at_level(logging.INFO), pytest.raises(StructuredCompletionError) as raised:
        structured(session)
    assert raised.value.diagnostics == {"native_code": "2139", "sql_state": "42601", "query_id": "query-id-123"}
    assert secret not in caplog.text and secret not in str(raised.value)
    assert "latency_ms=250" in caplog.text and "2139" in caplog.text
    assert len(session.calls) == 1


@pytest.mark.parametrize("code", ["budget_exhausted", "execution_cancelled", "worker_lease_lost",
                                  "authentication_required", "delegated_credentials_rotated"])
def test_stop_before_dispatch_is_not_optional_failure(code):
    error = RuntimeError("stop")
    error.error_code = code
    session = StructuredSession()
    def stop():
        raise error
    with pytest.raises(RuntimeError) as raised:
        structured(session, before_call=stop)
    assert raised.value is error and not session.calls


def test_cancel_in_flight_cancels_only_owned_query_and_propagates():
    error = RuntimeError("stop")
    error.error_code = "execution_cancelled"
    session, checks, reservations = StructuredSession(), [], []
    def check():
        checks.append(True)
        if session.collections:
            raise error
    with pytest.raises(RuntimeError) as raised:
        structured(session, check_active=check, before_call=lambda: reservations.append(True))
    assert raised.value is error and session.cancelled
    assert len(session.calls) == len(reservations) == 1
    assert session.collections[0]["block"] is False


def test_async_success_consumes_once_and_checks_after_completion():
    session, checks, reservations = StructuredSession(), [], []
    assert structured(session, check_active=lambda: checks.append(True),
                      before_call=lambda: reservations.append(True)) == ANSWER
    assert len(checks) == 4 and len(reservations) == 1 and not session.cancelled


def test_deadline_cancels_query_without_retry(monkeypatch):
    import app.core.cortex_completion as module
    ticks = iter([0, 8])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    session = StructuredSession()
    with pytest.raises(StructuredCompletionError, match="timeout"):
        structured(session, check_active=lambda: None)
    assert session.cancelled and len(session.calls) == 1


def test_expired_session_preserves_authentication_signal():
    error = RuntimeError("private SQL")
    error.errno = 390114
    with pytest.raises(RuntimeError) as raised:
        structured(StructuredSession(error))
    assert raised.value is error


def test_scout_failure_records_elapsed_time_and_keeps_no_sources(monkeypatch):
    from app.agent_tools import source_scout
    ticks = iter([1.0, 1.0, 1.5, 1.5])
    monkeypatch.setattr(source_scout.time, "perf_counter", lambda: next(ticks))
    result = source_scout.scout_sources(StructuredSession(RuntimeError("private")),
        SimpleNamespace(migration_agent_model_light="model"), target="D.T.NOTES", target_columns=[],
        inventory={"D.S.NOTES": []})
    assert result.latency_ms == 500 and not result.usable and result.sources == []


@pytest.mark.parametrize("confidence", [True, "0.9", float("nan"), float("inf"), 1.5, -1])
def test_classifier_and_scout_reject_invalid_confidence(confidence):
    from app.assistant_intent_classifier import classify_message
    from app.agent_tools.source_scout import scout_sources
    settings = SimpleNamespace(assistant_model_intent_routing=True, migration_agent_model_light="model")
    assert classify_message(StructuredSession({"intent": "MIGRATION_TASK", "confidence": confidence}),
                            settings, "map", has_run=False, awaiting=False) is None
    result = scout_sources(StructuredSession({"driving_source": "NOTES", "supporting_sources": [],
                                              "confidence": confidence}), settings,
                           target="D.T.NOTES", target_columns=[], inventory={"D.S.NOTES": []})
    assert not result.usable


def test_real_connector_qmark_serialization_offline():
    from snowflake.connector.connection import SnowflakeConnection
    from snowflake.connector.converter import SnowflakeConverter
    # No connection constructor, auth, or network. Exercise the installed
    # connector serializer, not a mock that assumes untyped bind parameters.
    connection = object.__new__(SnowflakeConnection)
    connection.converter = SnowflakeConverter()
    session = StructuredSession()
    structured(session)
    bindings = connection._process_params_qmarks(session.calls[0][1])
    assert [item["type"] for item in bindings.values()] == ["TEXT", "TEXT"]
    assert bindings["2"]["value"] == session.calls[0][1][1]
    old_bindings = connection._process_params_qmarks(["model", "prompt", json.dumps(FORMAT)])
    assert [item["type"] for item in old_bindings.values()] == ["TEXT"] * 3


def test_workbench_scout_budget_stops_before_provider_and_is_not_swallowed():
    from threading import RLock
    from app.agent_runtime.execution import BudgetExceededError, ExecutionBudget
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._settings = SimpleNamespace(migration_agent_model_light="model")
    handler._budget = ExecutionBudget(model_limit=1, tool_limit=5,
                                      category_limits={"specialist_model_calls": 0})
    handler._domain_lock = RLock()
    handler._scout_inventory = {("D.S",): {"D.S.NOTES": []}}
    calls = []
    class Session:
        def sql(self, text, params=None):
            calls.append(text)
            assert "AI_COMPLETE" not in text
            return SimpleNamespace(collect=lambda: [])
    handler._session = Session()
    with pytest.raises(BudgetExceededError):
        handler.scout_target_sources("D.T.NOTES", {"columns": []}, schemas=["D.S"])
    assert len(calls) == 1


def test_all_migrated_host_schemas_are_supported():
    from app.core.cortex_completion import _check_schema
    from app.assistant_intent_classifier import _SCHEMA, _NAME_SCHEMA
    from app.agent_tools.source_scout import _SCHEMA as SCOUT_SCHEMA
    from app.agent_tools.sql_debugger import MODEL_FIX_SCHEMA
    from app.agent_runs.attachment_facts import READ_SCHEMA
    for response_format in [_SCHEMA, _NAME_SCHEMA, SCOUT_SCHEMA, MODEL_FIX_SCHEMA, READ_SCHEMA]:
        _check_schema(response_format["schema"])



class _Query:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error

    def collect(self, statement_params=None):
        self.statement_params = statement_params
        if self.error:
            raise self.error
        return [SimpleNamespace(as_dict=lambda recursive=True: {"RESPONSE": self.result})]


class _Session:
    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.queries: list[str] = []
        self.query_objects: list[_Query] = []

    def sql(self, query: str, params=None):
        self.queries.append(query)
        response = self.responses.pop(0)
        query_object = _Query(error=response) if isinstance(response, Exception) else _Query(response)
        self.query_objects.append(query_object)
        return query_object


def test_complete_text_prefers_ai_complete() -> None:
    session = _Session(['{"overview":"ok"}'])
    assert complete_text(session, model="model", prompt="prompt") == '{"overview":"ok"}'
    assert session.queries == ["SELECT AI_COMPLETE(?, ?) AS RESPONSE"]


def test_complete_text_falls_back_for_unknown_current_function() -> None:
    session = _Session([
        RuntimeError("Unknown user-defined function AI_COMPLETE"),
        '{"overview":"legacy"}',
    ])
    assert "legacy" in complete_text(session, model="model", prompt="prompt")
    assert "SNOWFLAKE.CORTEX.COMPLETE" in session.queries[1]


def test_complete_text_reports_missing_caller_privilege() -> None:
    session = _Session([RuntimeError("insufficient privileges")])
    with pytest.raises(CortexCompletionUnavailable):
        complete_text(session, model="model", prompt="prompt")


def test_complete_text_applies_statement_timeout() -> None:
    session = _Session(['{"overview":"ok"}'])

    complete_text(session, model="model", prompt="prompt", timeout_seconds=12)

    assert session.query_objects[0].statement_params == {
        "STATEMENT_TIMEOUT_IN_SECONDS": 12
    }
