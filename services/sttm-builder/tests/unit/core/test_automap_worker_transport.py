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


def _with_review_history(request, *, history_chars):
    """Rows as autosave keeps them after earlier Auto-map runs: definition plus UI review history."""
    from app.schema.workspace_context import WorkbenchContextSnapshotV1
    rows = [{"id": f"row-{index}", "target_column": name, "source_columns": ["contacts.NAME"], "rule": "Direct",
             "status": "MAPPED", "selected_ai_candidate_id": "c1", "ai_review_status": "unreviewed",
             "validation": {"result": "valid"}, "ai_suggestions": [], "ai_generation": {"generationId": "g1"},
             "ai_candidates": [{"candidate_id": "c1", "confidence_reason": "r" * history_chars}],
             "ai_undo_snapshot": {"aiCandidates": [{"candidate_id": "old", "confidence_reason": "u" * history_chars}]}}
            for index, name in enumerate(["ADDR1", "NAME"])]
    workspace = WorkbenchContextSnapshotV1(mapping_rows=rows,
        auto_map_outcome={"mappings": {"NAME": "o" * history_chars}})
    return request.model_copy(update={"context": request.context.model_copy(update={"workspace_context": workspace})})


def test_review_history_is_not_sent_to_the_worker_so_reruns_do_not_grow_the_transfer():
    base = _request(uploaded=True, pattern_chars=5)
    request = _with_review_history(base, history_chars=20_000)
    before = request.model_dump(mode="json")
    assert len(request.model_dump_json().encode("utf-8")) > 32_000
    proxy = AutoMappingProxyClient(_settings())
    budgeted, diagnostics = proxy._budget_batch_request(request)
    assert diagnostics["final_bytes"] < 32_000
    workspace = budgeted.context.workspace_context
    assert workspace.auto_map_outcome is None
    assert [row.target_column for row in workspace.mapping_rows] == ["ADDR1", "NAME"]
    kept = workspace.mapping_rows[1].model_dump(mode="json")
    # The definition and its review state travel; only the history does not.
    assert kept["source_columns"] == ["contacts.NAME"] and kept["rule"] == "Direct"
    assert (kept["selected_ai_candidate_id"], kept["ai_review_status"], kept["validation"]) == ("c1", "unreviewed", {"result": "valid"})
    assert not {"ai_candidates", "ai_undo_snapshot", "ai_generation", "ai_suggestions"} & kept.keys()
    # The caller's request, which autosave and the checkpoint come from, is untouched.
    assert request.model_dump(mode="json") == before
    # Earlier runs' history no longer changes the transfer size.
    _, bare = proxy._budget_batch_request(_with_review_history(base, history_chars=0))
    assert diagnostics["final_bytes"] == bare["final_bytes"]


@pytest.mark.parametrize("meta", [{"automap_rules_policy": "rules-v2"}, {"automap_packet_policy": "frozen-packets-v1"}])
def test_frozen_jobs_keep_their_exact_review_history(meta):
    from app.core.automap_batch import canonical_model_wire_request
    request = _with_review_history(_request(uploaded=False, pattern_chars=5), history_chars=10)
    request = request.model_copy(update={"meta": {**request.meta, **meta}})
    workspace = canonical_model_wire_request(request).context.workspace_context
    row = workspace.mapping_rows[0].model_dump(mode="json")
    assert row["ai_candidates"] and row["ai_undo_snapshot"] and row["ai_generation"]
    assert workspace.auto_map_outcome == {"mappings": {"NAME": "o" * 10}}


def test_chat_keeps_the_previous_outcome_it_explains():
    from app.core.automap_batch import canonical_model_wire_request
    from app.schema.sttm_builder import Interface, STTMOperation
    request = _with_review_history(_request(uploaded=False, pattern_chars=5), history_chars=10)
    chat = request.model_copy(update={"operation": STTMOperation.CHAT,
                                      "data": request.data.model_copy(update={"intent": Interface.CHAT})})
    workspace = canonical_model_wire_request(chat).context.workspace_context
    assert workspace.auto_map_outcome == {"mappings": {"NAME": "o" * 10}}
    assert workspace.mapping_rows[0].model_dump(mode="json")["ai_candidates"]


def test_transport_overflow_names_its_largest_sections_without_content():
    from app.core.auto_mapping_proxy import _job_failure_error
    request = _request(uploaded=True, pattern_chars=100_000)
    with pytest.raises(AutoMappingTransportTooLargeError) as caught:
        AutoMappingProxyClient(_settings())._budget_batch_request(request)
    sections = caught.value.largest_sections
    assert sections[0]["section"] == "context.learning_context"
    assert sections[0]["bytes"] > 100_000
    assert all(set(item) == {"section", "bytes"} for item in sections)
    assert "x" * 50 not in json.dumps(sections)
    assert _job_failure_error(caught.value, request, {})["largest_sections"] == sections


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