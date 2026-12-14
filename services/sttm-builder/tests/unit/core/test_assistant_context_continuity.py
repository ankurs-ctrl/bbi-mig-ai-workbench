import json
from types import SimpleNamespace

import pytest

from app.core.agent_payload_budget import AgentPayloadBudgetError
from app.core.config import Settings
from app.core.sttm_builder import STTMBuilderService
from app.schema.sttm_builder import STTMBuilderEnvelopeRequest


def request(**context):
    return STTMBuilderEnvelopeRequest.model_validate({
        "request_id": "assistant-regression",
        "operation": "sttm.chat",
        "context": context,
        "data": {"intent": "CHAT", "message": "Why were targets not mapped?"},
    })


def test_large_chat_uses_exact_retrieval_before_initial_invocation():
    req = request(relation_graph={"nodes": [{
        "relation_id": "cte:source", "kind": "CTE", "alias": "source",
        "sql_text": "SELECT '" + "business rule " * 12000 + "' AS NOTE",
    }]})
    result = STTMBuilderService.project_agent_payload(req, Settings(_env_file=None))
    packet = json.loads(result.text)
    assert 'relation_sql:cte:source' in packet['context']['exact_context_retrieval']['sections']
    assert len(result.text) < 120000


@pytest.mark.parametrize("v2", [False, True])
def test_payload_failure_is_actionable_terminal_event(v2):
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace(assistant_streaming_v2=v2)
    service._with_intent_route = lambda req: req
    service._sanitize_request_semantic_context = lambda req: req
    service._should_reuse_prefetched_semantic_context = lambda req: True
    service._should_bypass_semantic_refresh = lambda req: False
    service._with_semantic_context = lambda req: (req, None)
    service._govern_request_for_model = lambda req, decision: req
    service._should_use_analyst = lambda req, semantic: False

    def fail_payload(req):
        raise AgentPayloadBudgetError("sensitive SQL must not appear in the error")

    service._build_agent_payload = fail_payload
    events = list(service.invoke_stream(request(), governance_decision=object()))
    assert len(events) == 2
    final = json.loads(events[-1].split("data: ", 1)[1])
    assert final["error"]["code"] == "ASSISTANT_CONTEXT_TOO_LARGE"
    assert final["request_id"] == "assistant-regression"
    assert final["meta"]["failed_phase"] == "payload"
    assert "sensitive SQL" not in events[-1]
    assert "invoking" not in "".join(events)


def test_all_outcomes_survive_when_not_present_in_mapping_rows():
    from app.core.assistant_context import project_assistant_context
    outcome = {"job_id": "job-1", "mappings": {
        f"DB.S.T.COL_{index}": {
            "source_attributes": [f"prepared.COL_{index}"],
            "candidate_source_attributes": [f"alternate.COL_{index}", f"raw.COL_{index}"],
            "confidence_score": .55,
            "confidence_reason": "Strongest available candidate; compare alternatives.",
            "unmatched_reason": f"Review business meaning {index}; raw candidate needs a join",
        }
        for index in range(37)
    }}
    payload = {"data": {"intent": "CHAT", "message": "Why few not mapped?"}, "context": {
        "workspace_context": {"mapping_rows": [{"id": str(index)} for index in range(32)], "auto_map_outcome": outcome},
        "learning_context": {"unrelated_historical_recipe": "x" * 200000},
    }}
    projected = project_assistant_context(payload)
    def expand(value):
        if isinstance(value, dict):
            if set(value) == {"$ctx"}:
                return projected["context_value_dictionary"][value["$ctx"]]
            return {key: expand(item) for key, item in value.items()}
        return [expand(item) for item in value] if isinstance(value, list) else value
    assert expand(projected["context"]["workspace_context"]["auto_map_outcome"]) == outcome
    assert len(projected["context"]["workspace_context"]["mapping_rows"]) == 32
    assert "learning_context" not in projected["context"]
    assert "learning_context" in payload["context"]
    assert "recorded Auto-Map" in projected["context"]["context_policy"]["answer_scope"]


def test_partial_live_overlay_keeps_sources_and_explicit_clear_removes_driver():
    from app.core.prepared_context import merge_workspace_overlay
    from app.schema.workspace_context import WorkbenchContextSnapshotV1
    baseline = {"source_tables": [{"database": "D", "schema": "S", "table": "T"}],
                "driving_relation_id": "cte:old", "filters": {"filter_sql": "ACTIVE = TRUE"}}
    overlay = WorkbenchContextSnapshotV1.model_validate({"page": "mapping", "driving_relation_id": None})
    merged = merge_workspace_overlay(baseline, overlay)
    assert merged.source_tables[0].table == "T"
    assert merged.driving_relation_id is None
    assert merged.filters.filter_sql == "ACTIVE = TRUE"


def test_cte_driver_alone_changes_prepared_identity():
    from app.core.prepared_context import PreparedWorkspaceContextService
    from app.schema.prepared_context import PreparedWorkspaceContextRequest
    service = PreparedWorkspaceContextService.__new__(PreparedWorkspaceContextService)
    service._access_fingerprint = "owner"
    original = PreparedWorkspaceContextRequest(workspace={"driving_relation_id": "cte:one"})
    changed = original.model_copy(deep=True)
    changed.workspace.driving_relation_id = "cte:two"
    assert service._identity(original) != service._identity(changed)


def test_transform_preserves_selected_mapping_and_required_semantics():
    from app.core.assistant_context import project_assistant_context
    selected = {"source_attributes": ["cte_source.NAME"], "source_dependencies": ["cte_base.NAME"],
                "expression": "COALESCE(cte_source.NAME, $FallbackName)", "mapping_mode": "source"}
    payload = {"data": {"intent": "TRANSFORM", "attributes": [{"selected_mapping": selected}]}, "context": {
        "relation_graph": {"nodes": [{"relation_id": "cte_source", "sql_text": "SELECT NAME FROM cte_base WHERE ACTIVE"}]},
        "workspace_context": {"driving_relation_id": "cte_source", "filters": {"filter_sql": "ACTIVE"}},
    }}
    projected = project_assistant_context(payload)
    assert projected["data"]["attributes"][0]["selected_mapping"] == selected
    assert projected["context"]["relation_graph"] == payload["context"]["relation_graph"]
    assert projected["context"]["workspace_context"]["driving_relation_id"] == "cte_source"


def test_warm_handle_hydrates_semantics_without_erasing_live_selection():
    import app.main  # Initialize the application router tree before its leaf.
    from app.routers.sttm_builder import _hydrate_prepared_workspace
    semantic = [{"table": {"database": "D", "schema": "S", "table": "T"}, "semantic_model": {"description": "meaning"}}]
    prepared = SimpleNamespace(workspace_context_hash="hash", semantic_bundle_id="bundle", semantic_bundle_hash="semhash",
                               learning_context_id=None, learning_context_hash=None, artifact_refs=[])
    service = SimpleNamespace(hydrate=lambda identifier: {"prepared": prepared, "workspace": {
        "project_id": "p", "sttm_id": "m", "source_tables": [{"database": "D", "schema": "S", "table": "T"}],
        "_prepared_semantic_context": semantic, "checked_mapping_row_ids": ["old"],
    }})
    req = request(project_id="p", sttm_id="m", workspace_context_id="id", workspace_context_hash="hash",
                  workspace_context={"project_id": "p", "sttm_id": "m", "checked_mapping_row_ids": ["new"], "page": "mapping"})
    hydrated = _hydrate_prepared_workspace(req, service)
    assert hydrated.context.semantic_context[0].semantic_model["description"] == "meaning"
    assert hydrated.context.workspace_context.checked_mapping_row_ids == ["new"]
    assert hydrated.context.workspace_context.source_tables[0].table == "T"
    with pytest.raises(Exception, match="different workspace"):
        _hydrate_prepared_workspace(req.model_copy(update={"context":req.context.model_copy(update={"sttm_id":"other"})}), service)


@pytest.mark.parametrize("change", [None, "source", "clear", "driver", "filter"])
def test_full_snapshot_reuses_semantics_only_for_unchanged_inputs(change):
    import app.main
    from app.routers.sttm_builder import _hydrate_prepared_workspace
    from app.schema.workspace_context import WorkbenchContextSnapshotV1

    semantic = [{"table": {"database": "D", "schema": "S", "table": "T"},
                 "semantic_model": {"description": "meaning"}}]
    workspace = {"project_id": "p", "sttm_id": "m",
                 "source_tables": [{"database": "D", "schema": "S", "table": "T"}],
                 "driving_relation_id": "D.S.T", "_prepared_semantic_context": semantic}
    prepared = SimpleNamespace(
        workspace_context_hash="hash", semantic_bundle_id="bundle", semantic_bundle_hash="semhash",
        learning_context_id="learning", learning_context_hash="learnhash", artifact_refs=[],
    )
    service = SimpleNamespace(hydrate=lambda identifier: {
        "prepared": prepared, "workspace": workspace, "learning_context": {"evidence": "exact"},
    })
    snapshot = WorkbenchContextSnapshotV1.model_validate(workspace).model_dump(mode="json")
    snapshot["checked_mapping_row_ids"] = ["new"]
    if change == "source":
        snapshot["source_tables"][0]["table"] = "OTHER"
    elif change == "clear":
        snapshot["source_tables"] = []
    elif change == "driver":
        snapshot["driving_relation_id"] = None
    elif change == "filter":
        snapshot["filters"]["filter_sql"] = "ACTIVE = TRUE"
    hydrated = _hydrate_prepared_workspace(request(
        project_id="p", sttm_id="m", workspace_context_id="id", workspace_context_hash="hash",
        workspace_context=snapshot,
    ), service)
    assert hydrated.context.workspace_context.checked_mapping_row_ids == ["new"]
    if change is None:
        assert hydrated.context.prepared_context_hash == "hash"
        assert hydrated.context.semantic_bundle_id == "bundle"
        assert hydrated.context.semantic_context[0].semantic_model["description"] == "meaning"
        assert hydrated.context.learning_context == {"evidence": "exact"}
    else:
        assert hydrated.context.prepared_context_hash is None
        assert hydrated.context.semantic_bundle_id is None
        assert not hydrated.context.semantic_context
        assert hydrated.context.learning_context is None


def test_completed_stream_is_not_followed_by_error_on_deferred_write_failure():
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace(assistant_streaming_v2=True, chat_deferred_writes_v1=True, agent_request_scoped_analyst_v1=False)
    service._with_intent_route = lambda req: req
    service._sanitize_request_semantic_context = lambda req: req
    service._should_reuse_prefetched_semantic_context = lambda req: True
    service._should_bypass_semantic_refresh = lambda req: False
    service._with_semantic_context = lambda req: (req, None)
    service._govern_request_for_model = lambda req, decision: req
    service._should_use_analyst = lambda req, semantic: False
    service._build_agent_payload = lambda req: "hello"
    service._prepare_conversation_continuity = lambda *args: None
    service._model_guard = SimpleNamespace(assert_model_target_allowed=lambda **kwargs: None)
    service._should_reset_thread = lambda req: True
    service._agent = SimpleNamespace(stream_events=lambda *args, **kwargs: iter([]))
    service._agent_name = "TEST_AGENT"
    from app.schema.sttm_builder import STTMBuilderResponse, STTMStatus
    response = STTMBuilderResponse.from_invocation(request(), thread_id="thread", parent_message_id=None, agent=None, result=None, message="Answer", status=STTMStatus.COMPLETED)
    service._build_chat_response = lambda *args, **kwargs: response
    service._analyst_delegation = lambda response: None
    service._needs_analyst_derived_fallback = lambda *args: False
    service._postflight_guard = SimpleNamespace(finalize_sttm_response=lambda response, decision: response)
    service._attach_response_artifact_descriptor = lambda *args, **kwargs: None

    def fail_write(*args, **kwargs):
        raise RuntimeError("deferred write failed")
    service._persist_response_artifact = fail_write
    events = list(service.invoke_stream(request(), governance_decision=object()))
    assert sum(event.startswith("event: response.completed") for event in events) == 1
    assert not any(event.startswith("event: response.failed") for event in events)


def test_legacy_outcome_restore_is_owner_and_workspace_scoped():
    calls = []
    class Session:
        def sql(self, text, params):
            calls.append((text, params))
            row = {"JOB_ID": "job-1", "REQUEST_ID": "run-1", "CONTEXT_HASH": "hash",
                   "CREATED_AT": "today", "STATUS": "partial_failure", "MAPPINGS": '{"T.MISSING":{"unmatched_reason":"No field"}}', "REVIEW": "{}"}
            return SimpleNamespace(collect=lambda: [SimpleNamespace(as_dict=lambda: row)])
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._session = Session()
    service._settings = SimpleNamespace(qualify_metadata_object_name=lambda name: name)
    req = request(project_id="p", sttm_id="m", workspace_context={"project_id": "p", "sttm_id": "m"})
    restored = service.restore_auto_map_outcome(req, owner="owner")
    assert calls[0][1] == ["owner", "p", "m"]
    assert "STATUS IN ('completed', 'partial_failure')" in calls[0][0]
    assert restored.context.workspace_context.auto_map_outcome["status"] == "partial_failure"
    assert restored.context.workspace_context.auto_map_outcome["mappings"]["T.MISSING"]["unmatched_reason"] == "No field"
    assert req.context.workspace_context.auto_map_outcome is None
    service.restore_auto_map_outcome(restored, owner="owner")
    assert len(calls) == 1


def test_transform_scopes_semantic_detail_but_keeps_complete_population_graph():
    from copy import deepcopy
    from app.core.assistant_context import _scope_transform_semantics
    graph = {"nodes": [
        {"relation_id": "cte:user", "alias": "cte_user", "derived_source_id": "cte:user",
         "sql_text": "SELECT * FROM D.S.USERS", "base_relation_ids": ["D.S.USERS"]},
        {"relation_id": "D.S.USERS", "table": {"database": "D", "schema": "S", "table": "USERS"}},
        {"relation_id": "cte:population", "sql_text": "SELECT * FROM D.S.OTHER WHERE ACTIVE = TRUE"}],
        "edges": [{"predicate": "cte_user.ID = cte_population.ID"}], "value_bindings": [{"value": "fallback"}]}
    payload = {"context": {"relation_graph": graph, "target_table": "D.S.TARGET", "semantic_context": [
        {"table": "D.S.USERS", "semantic_model": {"attributes": [{"name": "ID", "description": "Exact meaning"}]}},
        {"table": "D.S.DERIVED", "semantic_model": {"derived_source_id": "cte:user"}},
        {"table": "D.S.OTHER", "semantic_model": {"description": "Other field meanings"}},
        {"table": "D.S.TARGET", "semantic_model": {"attributes": [{"name": "OwnerId"}]}}]},
        "data": {"attributes": [{"selected_mapping": {"source_attributes": ["cte_user.ID"], "expression": "cte_user.ID"}}]}}
    original = deepcopy(payload)
    _scope_transform_semantics(payload)
    assert payload["context"]["relation_graph"] == original["context"]["relation_graph"]
    assert [item["table"] for item in payload["context"]["semantic_context"]] == ["D.S.USERS", "D.S.DERIVED", "D.S.TARGET"]
    assert payload["context"]["semantic_context"][0] == original["context"]["semantic_context"][0]
    original["data"]["attributes"][0]["selected_mapping"]["source_attributes"] = ["unknown.ID"]
    unchanged = deepcopy(original)
    _scope_transform_semantics(original)
    assert original == unchanged


@pytest.mark.parametrize("mode,value", [("constant", None), ("constant", ""), ("attribute", "$BackupOwnerID")])
def test_manual_value_mappings_keep_exact_contract(mode, value):
    from app.core.assistant_context import project_assistant_context
    selected = {"mapping_mode": mode, "constant_value": value, "source_attributes": [],
                "value_binding_ids": ["binding-1"] if mode == "attribute" else []}
    payload = {"context": {"workspace_context": {"driving_relation_id": None, "filters": {"filter_sql": "ACTIVE"}},
                           "relation_graph": {"nodes": [], "value_bindings": [{"binding_id": "binding-1", "value": "governed"}]}},
               "data": {"intent": "TRANSFORM", "attributes": [{"target_attribute": "OWNER", "selected_mapping": selected}]}}
    projected = project_assistant_context(payload)
    assert projected["data"]["attributes"][0]["selected_mapping"] == selected
    assert projected["context"]["workspace_context"]["filters"]["filter_sql"] == "ACTIVE"


def test_missing_prepared_handle_requires_live_sources_or_refresh():
    import app.main
    from fastapi import HTTPException
    from app.routers.sttm_builder import _hydrate_prepared_workspace
    service = SimpleNamespace(hydrate=lambda identifier: None)
    req = request(workspace_context_id="expired", workspace_context={"page": "mapping"})
    with pytest.raises(HTTPException) as error:
        _hydrate_prepared_workspace(req, service)
    assert error.value.status_code == 409
    live = request(workspace_context_id="expired", workspace_context={"source_tables": [{"database": "D", "schema": "S", "table": "T"}]})
    restored = _hydrate_prepared_workspace(live, service)
    assert restored.context.workspace_context_id is None
    assert restored.context.workspace_context.source_tables[0].table == "T"


@pytest.mark.parametrize("canonical", [True, False])
def test_invalid_optional_agent_semantic_metadata_does_not_discard_chat(canonical):
    from app.schema.sttm_builder import STTMBuilderResponse

    service = STTMBuilderService.__new__(STTMBuilderService)
    data = {"intent": "CHAT", "status": "completed", "agent": None, "result": None,
            "message": "No source tables are selected.",
            "semantic_refresh_status": {"bundle_id": None, "status": "ready"}}
    envelope = {"contract_version": "1.0", "operation": "sttm.chat", "data": data} if canonical else data
    parsed = service._parse_chat_response(json.dumps(envelope))
    assert parsed[2] == "No source tables are selected."
    assert parsed[10] is None
    warnings = service._normalize_response_warnings(parsed[3])
    assert any(warning.code == "INVALID_AGENT_SEMANTIC_STATUS" for warning in warnings)
    response = STTMBuilderResponse.from_invocation(
        request(), thread_id="thread", parent_message_id=None, agent=parsed[0], result=parsed[1],
        message=parsed[2], status=parsed[6], warnings=warnings, semantic_refresh_status=parsed[10],
    )
    assert response.message == parsed[2]
    assert response.error is None