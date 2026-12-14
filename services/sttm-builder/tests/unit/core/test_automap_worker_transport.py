import copy
import json

import pytest
from pydantic import ValidationError

from app.core.auto_mapping_proxy import (
    AutoMappingProxyClient,
    AutoMappingTransportTooLargeError,
)
from app.core.config import Settings
from app.core.sttm_builder import STTMBuilderService
from app.schema.sttm_builder import STTMBuilderEnvelopeRequest


def _request(*, uploaded: bool, pattern_chars: int = 20_000):
    source = {"database": "DB", "schema": "SRC", "table": "CONTACTS"}
    target = {"database": "DB", "schema": "TGT", "table": "HOUSEHOLD"}
    patterns = [{
        "pattern": {
            "pattern_id": "historical-1",
            "target_contract": {"target_column": "NAME"},
            "mapping_recipe": {"expression": "CONTACTS.NAME", "rule_type": "Direct"},
            "derived_dependencies": [{"name": "Historical", "sql_text": "x" * pattern_chars}],
        },
    }]
    sql = "WITH base AS (SELECT * FROM DB.SRC.CONTACTS) SELECT * FROM base WHERE ID IS NOT NULL"
    node = {
        "relation_id": "sql-cte:source" if uploaded else "contacts",
        "alias": "uploaded_source" if uploaded else "contacts",
        "kind": "CTE" if uploaded else "PHYSICAL_TABLE",
        "table": None if uploaded else source,
        "derived_source_id": "sql-cte:source" if uploaded else None,
        "sql_text": sql if uploaded else None,
        "output_columns": [{"name": "NAME", "data_type": "VARCHAR"}],
    }
    return STTMBuilderEnvelopeRequest.model_validate({
        "operation": "sttm.auto_map",
        "request_id": "transport-regression",
        "context": {
            "source_tables": [source],
            "target_table": target,
            "driving_table": None if uploaded else source,
            "prepared_context_hash": "unchanged-prepared-hash",
            "relation_graph": {"nodes": [node], "edges": []},
            "semantic_context": [{"table": source, "semantic_model": {
                "description": "Business meaning must survive transport.",
            }}],
            "derived_source_lineage": [{
                "name": "UploadedSource", "sql_text": sql,
            }] if uploaded else [],
            "learning_context": {"target_mapping_patterns": patterns},
            "execution_context": {
                "context_key": "test-context",
                "target_mapping_patterns": copy.deepcopy(patterns),
                "retrieved_learning_ids": ["historical-1"],
            },
        },
        "data": {"intent": "AUTO_MAP", "attributes": [
            {"target_table": target, "target_attribute": "ADDR1"},
            {"target_table": target, "target_attribute": "NAME"},
        ]},
    })


def _settings(**overrides):
    return Settings(_env_file=None, **{
        "AGENT_OUTBOUND_MESSAGE_MAX_CHARS": 30_000,
        "AGENT_OUTBOUND_MESSAGE_MAX_BYTES": 32_000,
        "AGENT_CALLER_INLINE_FALLBACK_LIMIT_BYTES": 32_000,
        "AUTO_MAPPING_SERVICE_URL": "http://worker.internal:8000",
        **overrides,
    })


@pytest.mark.parametrize("transform", [False, True])
def test_legacy_planner_accounts_for_json_message_escaping(monkeypatch, transform):
    from app.core.assistant_retrieval import budget_messages
    from app.core.agent_payload_budget import budget_agent_payload as real_budget
    calls = []

    def budget(raw, **kwargs):
        calls.append(kwargs["max_chars"])
        assert kwargs["compact_encoding"] is True
        # Simulate the existing compactor filling the available prompt budget.
        return real_budget({"data": "x" * max(1, kwargs["max_chars"] - 20)},
                           max_chars=kwargs["max_chars"], max_bytes=kwargs["max_bytes"], enabled=False)

    monkeypatch.setattr("app.core.sttm_builder.budget_agent_payload", budget)
    settings = _settings(AGENT_OUTBOUND_MESSAGE_MAX_CHARS=1000, AGENT_OUTBOUND_MESSAGE_MAX_BYTES=1000)
    request = _request(uploaded=False, pattern_chars=5)
    if transform:
        from app.schema.sttm_builder import Interface, STTMOperation
        request.operation = STTMOperation.TRANSFORM
        request.data.intent = Interface.TRANSFORM
        request.meta["auto_map_stage"] = "complex_transformation"
    result = STTMBuilderService.project_agent_payload(request, settings)
    budget_messages([{"role": "user", "content": [{"type": "text", "text": result.text}]}],
                    max_chars=1000, max_bytes=1000)
    assert len(calls) > 1
    assert calls[1] < calls[0]


@pytest.mark.parametrize("uploaded", [False, True], ids=["manual", "sql-upload"])
def test_worker_transport_restores_exact_context_without_truncation(uploaded):
    request = _request(uploaded=uploaded)
    original = request.model_dump(mode="json", exclude_none=True)
    wire = request.to_worker_payload()
    assert len(json.dumps(original)) > 32_000
    assert len(json.dumps(wire)) < 32_000
    assert "target_mapping_patterns" not in wire["context"]["execution_context"]
    assert wire["context"]["learning_context"] == original["context"]["learning_context"]
    restored = STTMBuilderEnvelopeRequest.model_validate_json(json.dumps(wire))
    assert restored == request
    assert request.model_dump(mode="json", exclude_none=True) == original
    assert restored.context.execution_context.target_mapping_patterns is not restored.context.learning_context.target_mapping_patterns

    proxy = AutoMappingProxyClient(_settings())
    budgeted, diagnostics = proxy._budget_batch_request(request)
    assert budgeted == request
    assert diagnostics["final_bytes"] < 32_000
    assert diagnostics["compacted"] is False
    # No reference marker reaches the model; it sees the exact original input.
    before = STTMBuilderService.project_agent_payload(request, _settings()).text
    after = STTMBuilderService.project_agent_payload(budgeted, _settings()).text
    assert before == after
    assert "execution_patterns_from_learning_v1" not in after


def test_distinct_execution_patterns_are_never_dropped():
    request = _request(uploaded=False, pattern_chars=5)
    request.context.execution_context.target_mapping_patterns[0]["pattern"]["pattern_id"] = "different"
    wire = request.to_worker_payload()
    assert "execution_patterns_from_learning_v1" not in wire["meta"]
    assert wire["context"]["execution_context"]["target_mapping_patterns"][0]["pattern"]["pattern_id"] == "different"
    assert STTMBuilderEnvelopeRequest.model_validate(wire) == request


@pytest.mark.parametrize("uploaded", [False, True], ids=["manual", "sql-upload"])
def test_many_shared_recipes_fit_transport_without_removing_any_candidate(uploaded):
    request = _request(uploaded=uploaded, pattern_chars=24_000)
    template = request.context.learning_context.target_mapping_patterns[0]
    patterns = []
    for index in range(93):
        candidate = copy.deepcopy(template)
        candidate["pattern"]["pattern_id"] = f"historical-{index}"
        patterns.append(candidate)
    request.context.learning_context.target_mapping_patterns = patterns
    request.context.execution_context.target_mapping_patterns = copy.deepcopy(patterns)
    limit = 4_194_304
    assert len(request.model_dump_json().encode("utf-8")) > limit
    proxy = AutoMappingProxyClient(_settings(AGENT_CALLER_INLINE_FALLBACK_LIMIT_BYTES=limit))
    restored, diagnostics = proxy._budget_batch_request(request)
    assert diagnostics["final_bytes"] < limit
    assert restored == request
    assert len(restored.context.learning_context.target_mapping_patterns) == 93


@pytest.mark.parametrize("broken", ["missing-learning", "conflicting-copy", "invalid-marker", "invalid-context"])
def test_invalid_reference_fails_instead_of_losing_patterns(broken):
    request = _request(uploaded=True, pattern_chars=5)
    wire = request.to_worker_payload()
    if broken == "missing-learning":
        wire["context"].pop("learning_context")
    elif broken == "conflicting-copy":
        wire["context"]["execution_context"]["target_mapping_patterns"] = []
    elif broken == "invalid-context":
        wire["context"] = "invalid"
    else:
        wire["meta"]["execution_patterns_from_learning_v1"] = "true"
    with pytest.raises(ValidationError, match="Invalid worker execution-pattern reference"):
        STTMBuilderEnvelopeRequest.model_validate(wire)


def test_shared_transport_overflow_does_not_retry_singleton_batches(monkeypatch):
    request = _request(uploaded=True, pattern_chars=100_000)
    settings = _settings()
    proxy = AutoMappingProxyClient(settings)
    projected = STTMBuilderService.project_agent_payload(_request(uploaded=False, pattern_chars=5), settings)
    monkeypatch.setattr(STTMBuilderService, "project_agent_payload", lambda *args, **kwargs: projected)
    calls = []

    def invoke(batch, **kwargs):
        calls.append(len(batch.data.attributes))
        return proxy._budget_batch_request(batch)

    monkeypatch.setattr(proxy, "_invoke_batch", invoke)
    with pytest.raises(AutoMappingTransportTooLargeError, match="not the Cortex prompt limit"):
        proxy._invoke_complete_batch(request, headers={}, batch_index=0)
    assert calls == [2]


def test_dispatch_uses_compact_wire_and_worker_restores_context(monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.deps import get_sttm_builder_service
    from app.auto_mapping_worker.main import app

    request = _request(uploaded=True)
    received = []

    class FakeService:
        async def invoke_auto_map_parallel(self, envelope):
            received.append(envelope)
            from tests.unit.core.test_auto_mapping_proxy import _response
            return _response(envelope)

    app.dependency_overrides[get_sttm_builder_service] = lambda: FakeService()
    try:
        with TestClient(app) as worker:
            class FakeHttpClient:
                def __init__(self, **kwargs):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def post(self, endpoint, *, headers, json):
                    assert "target_mapping_patterns" not in json["context"]["execution_context"]
                    return worker.post("/api/v1/auto-mapping/invoke", json=json)

            monkeypatch.setattr("app.core.auto_mapping_proxy.httpx.Client", FakeHttpClient)
            proxy = AutoMappingProxyClient(_settings())
            proxy._invoke_batch_unlimited(request, headers={}, batch_index=0)
    finally:
        app.dependency_overrides.pop(get_sttm_builder_service, None)
    assert received == [request]