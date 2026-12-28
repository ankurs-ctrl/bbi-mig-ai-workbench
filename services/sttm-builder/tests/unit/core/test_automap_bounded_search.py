from copy import deepcopy

import pytest

from app.core.automap_policy import POLICY_VERSION
from app.core.automap_retrieval import AutoMapContext
from tests.unit.core.test_automap_retrieval import payload


def store():
    value = payload(description_size=0)
    value["context"]["learning_context"] = {"automap_policy_version": POLICY_VERSION}
    return AutoMapContext(value)


def recipe(identity):
    return {"pattern": {"pattern_id": identity, "target_contract": {"target_column": "NAME0"},
                        "mapping_recipe": {"expression": "TRIM(a.X47)"}, "validation_status": "published"},
            "compatibility_tier": 1}


def test_initial_discovery_has_one_shared_positive_slot():
    context = store()
    context.discover_batch(lambda targets: {target: {"evidence": {
        "canonical_target_mapping_patterns": [recipe(str(index)) for index in range(100)],
        "search_hydrated_evidence": [{"knowledge_id": "another", "validation_status": "validated"}]},
        "diagnostics": {"status": "available"}} for target in targets})
    assert sum(len(records) for records in context.evidence["NAME0"].values()) == 1
    assert sum(len(records) for records in context.available_evidence["NAME0"].values()) == 101


def test_refined_search_is_real_cached_and_bounded():
    context = store()
    context.discover_batch(lambda targets: {target: {"evidence": {"canonical_target_mapping_patterns": [recipe("primary")]},
                                          "diagnostics": {"status": "available"}} for target in targets})
    calls = []
    def search(targets, **options):
        calls.append((targets, options))
        return {target: {"evidence": {"canonical_target_mapping_patterns": [recipe("alternative"), recipe("extra")]},
                         "diagnostics": {"status": "available"}} for target in targets}
    delegation = {"tool": "SearchMappingEvidence", "snapshot_hash": context.snapshot_hash, "operation": "search_more",
                  "targets": ["NAME0"], "reason": "ambiguous_candidates", "query": "Legal household name"}
    first = context.search_more(delegation, search, max_rounds=2, max_bytes=12000)
    assert context.search_more(delegation, search, max_rounds=2, max_bytes=12000) == first
    assert len(calls) == 1 and calls[0][1]["excluded_ids"] == ["primary"]
    assert len(context.evidence["NAME0"]["canonical_target_mapping_patterns"]) == 2
    context.search_more({**delegation, "query": "Second refinement"}, search, max_rounds=2, max_bytes=12000)
    final = context.search_more({**delegation, "query": "Third refinement"}, search, max_rounds=2, max_bytes=12000)
    assert final["status"] == "budget_exhausted" and len(calls) == 2
    saved = deepcopy(context.evidence)
    with pytest.raises(ValueError):
        context.search_more({**delegation, "targets": ["FOREIGN"]}, search, max_rounds=2, max_bytes=12000)
    assert context.evidence == saved


def test_selected_precedent_occupies_primary_and_negative_survives_reselection():
    context = store()
    context.evidence["NAME0"]["mapping_precedents"] = [{"precedent_sttm_id": "published", "mappings": []}]
    negative = {"category": "corrections", "record": {"correction_id": "c1", "incorrect_source": ["bad.X"]}}
    context.discover_batch(lambda targets: {target: {"evidence": {
        "canonical_target_mapping_patterns": [recipe("competing")], "mandatory_negative_evidence": [negative]}}
        for target in targets})
    assert "canonical_target_mapping_patterns" not in context.evidence["NAME0"]
    assert context.evidence["NAME0"]["mandatory_negative_evidence"] == [negative]


def test_positive_learning_budget_fails_without_truncation():
    from app.core.agent_payload_budget import AgentPayloadBudgetError
    context = store()
    large = recipe("large")
    large["pattern"]["mapping_recipe"]["expression"] = "X" * 2000
    context.evidence["NAME0"]["canonical_target_mapping_patterns"] = [large]
    with pytest.raises(AgentPayloadBudgetError):
        context.check_positive_budget(1024)
    assert context.evidence["NAME0"]["canonical_target_mapping_patterns"][0] == large


def test_positive_learning_budget_is_per_target_not_a_batch_total():
    from app.core.agent_payload_budget import AgentPayloadBudgetError
    value = payload(target_count=10, description_size=0)
    value["context"]["learning_context"] = {"automap_policy_version": POLICY_VERSION}
    context = AutoMapContext(value)
    for target in context.targets:
        sized = recipe(target)
        sized["pattern"]["mapping_recipe"]["expression"] = "X" * 2500
        context.evidence[target]["canonical_target_mapping_patterns"] = [sized]
    # Ten relevant recipes exceed one target's ceiling only in total; the batch may proceed.
    total = context.check_positive_budget(4096)
    assert total > 4096 * 2
    oversized = next(iter(context.targets))
    context.evidence[oversized]["canonical_target_mapping_patterns"][0]["pattern"]["mapping_recipe"]["expression"] = "X" * 5000
    with pytest.raises(AgentPayloadBudgetError):
        context.check_positive_budget(4096)


def test_physical_search_work_counted_once_and_excess_rejected():
    context = store()
    context.discover_batch(lambda targets: {target: {"diagnostics": {"query_count": 2, "returned_id_count": 3,
        "canonical_read_count": 1}} for target in targets})
    assert context.search_work["query_count"] == 2
    with pytest.raises(ValueError, match="Physical Search"):
        context._record_search_work({"NAME0": {"diagnostics": {"returned_id_count": 13}}}, 1)


def test_parallel_fallback_reads_scale_with_targets_but_stay_bounded():
    context = store()
    fanout = {"parallel_fallback": True, "query_count": 6, "canonical_read_count": 4 * 3 + 1}
    context._record_search_work({"NAME0": {"diagnostics": dict(fanout)}}, 3)
    assert context.search_work["canonical_read_count"] == 13
    with pytest.raises(ValueError, match="Physical Search"):
        context._record_search_work({"NAME0": {"diagnostics": {**fanout, "canonical_read_count": 14}}}, 3)
    with pytest.raises(ValueError, match="Physical Search"):
        context._record_search_work({"NAME0": {"diagnostics": {"canonical_read_count": 6}}}, 3)


def test_search_scope_and_snapshot_cannot_be_widened_and_query_is_optional():
    from app.core.automap_tools import normalize_delegation
    context = store()
    request = {"tool": "SearchMappingEvidence", "snapshot_hash": context.snapshot_hash, "operation": "search_more",
               "targets": ["NAME0"], "reason": "missing_rule"}
    assert normalize_delegation(request, context.snapshot_hash)["query"] == ""
    for change in ({"project_id": "foreign"}, {"service": "ANY"}, {"snapshot_hash": "stale"}, {"reason": "anything"}):
        with pytest.raises(ValueError):
            normalize_delegation({**request, **change}, context.snapshot_hash)


def test_oversized_search_response_rolls_back_evidence_but_spends_physical_round():
    from app.core.agent_payload_budget import AgentPayloadBudgetError
    context = store()
    saved = deepcopy(context.evidence)
    request = {"tool": "SearchMappingEvidence", "snapshot_hash": context.snapshot_hash, "operation": "search_more",
               "targets": ["NAME0"], "reason": "missing_rule"}
    with pytest.raises(AgentPayloadBudgetError):
        context.search_more(request, lambda targets, **opts: {"NAME0": {"evidence": {
            "canonical_target_mapping_patterns": [recipe("alternate")]}, "diagnostics": {"detail": "X" * 2000}}},
            max_rounds=2, max_bytes=1024)
    assert context.evidence == saved and context.search_rounds == 1


def test_rejected_alternative_replaced_without_evicting_primary_or_history():
    context = store()
    context.discover_batch(lambda targets: {target: {"evidence": {"canonical_target_mapping_patterns": [recipe("primary")]}}
                                          for target in targets})
    request = {"tool": "SearchMappingEvidence", "snapshot_hash": context.snapshot_hash, "operation": "search_more",
               "targets": ["NAME0"], "reason": "ambiguous_candidates"}
    context.search_more(request, lambda targets, **opts: {"NAME0": {"evidence": {
        "canonical_target_mapping_patterns": [recipe("alternative")]}}}, max_rounds=2, max_bytes=12000)
    context.search_more({**request, "query": "Different household interpretation", "rejected_ids": ["alternative"]},
        lambda targets, **opts: {"NAME0": {"evidence": {"canonical_target_mapping_patterns": [recipe("replacement")]}}},
        max_rounds=2, max_bytes=12000)
    assert {record["pattern"]["pattern_id"] for record in context.evidence["NAME0"]["canonical_target_mapping_patterns"]} == {"primary", "replacement"}
    assert len(context.available_evidence["NAME0"]["canonical_target_mapping_patterns"]) == 3
    with pytest.raises(ValueError, match="immutable"):
        context.search_more({**request, "rejected_ids": ["primary"]}, lambda **opts: {}, max_rounds=2, max_bytes=12000)


def test_search_more_runs_in_owning_batch_loop_and_replaces_exact_evidence():
    import json
    from types import SimpleNamespace
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest
    from tests.unit.core.test_automap_retrieval import ScriptedAgent, service
    from scripts.automap_message_sizes import expand_packet

    class SearchAgent(ScriptedAgent):
        def run_detailed(self, messages, **kwargs):
            if not self.calls:
                self.calls.append((deepcopy(messages), kwargs))
                packet = expand_packet(json.loads(messages[0]["content"][0]["text"]))
                request = {"tool": "SearchMappingEvidence", "snapshot_hash": packet["context"]["auto_map_retrieval"]["snapshot_hash"],
                           "operation": "search_more", "targets": ["NAME0"], "reason": "missing_rule"}
                return json.dumps({"meta": {"delegation": request}}), "search-thread", {}
            return super().run_detailed(messages, **kwargs)

    value = payload(description_size=0)
    value["context"]["learning_context"] = {}
    agent = SearchAgent()
    builder = service(agent)
    calls = []
    def discover(req, targets, **options):
        calls.append(options)
        return {target: {"evidence": {"canonical_target_mapping_patterns": [recipe("alternative" if options else "primary")]},
                         "diagnostics": {"status": "available", "query_count": 2}} for target in targets}
    builder._discover_auto_map_batch_evidence = discover
    raw, _thread, metadata = builder._invoke_retrieval_auto_map(STTMBuilderEnvelopeRequest.model_validate(value), SimpleNamespace())
    assert calls == [{}, {"query_refinement": "", "excluded_ids": ["primary"], "followup": True}]
    assert metadata["auto_map_retrieval"]["additional_search_rounds"] == 1
    assert metadata["auto_map_retrieval"]["search_work"]["query_count"] == 4
    assert json.loads(raw)["data"]["result"]["mappings"]["NAME0"]["source_attributes"] == ["a.X47"]
    final = expand_packet(json.loads(agent.calls[-1][0][0]["content"][0]["text"]))
    evidence_reads = [item for item in final["retrieved_auto_map_context"] if item.get("request", {}).get("operation") == "evidence"
                      and item["request"].get("category") == "canonical_target_mapping_patterns"]
    assert len(evidence_reads) == 1
    assert {item["pattern"]["pattern_id"] for item in evidence_reads[0]["result"]["data"]} == {"primary", "alternative"}


def test_rejected_evidence_handle_cannot_be_read_as_current_dependency():
    context = store()
    context.evidence["NAME0"]["canonical_target_mapping_patterns"] = [recipe("replacement")]
    context.historical_dependencies["historical:old"] = {"sql_text": "SELECT old"}
    context.historical_dependency_owners["historical:old"] = ("NAME0", "canonical_target_mapping_patterns", {"old"})
    with pytest.raises(ValueError, match="inactive evidence"):
        context.read({"tool": "AUTO_MAP_CONTEXT", "snapshot_hash": context.snapshot_hash,
                      "operation": "dependency", "relation_id": "historical:old"}, max_bytes=12000)


def test_changed_canonical_body_does_not_mix_versions_within_run():
    context = store()
    context.discover_batch(lambda targets: {target: {"evidence": {"canonical_target_mapping_patterns": [recipe("primary")]}}
                                          for target in targets})
    changed = recipe("primary")
    changed["pattern"]["mapping_recipe"]["expression"] = "LOWER(a.X47)"
    request = {"tool": "SearchMappingEvidence", "snapshot_hash": context.snapshot_hash, "operation": "search_more",
               "targets": ["NAME0"], "reason": "missing_rule"}
    saved = deepcopy(context.evidence)
    with pytest.raises(ValueError, match="frozen run"):
        context.search_more(request, lambda targets, **opts: {"NAME0": {"evidence": {
            "canonical_target_mapping_patterns": [changed]}}}, max_rounds=2, max_bytes=12000)
    assert context.evidence == saved


def test_discovery_never_overwrites_prepared_mandatory_negatives():
    context = store()
    prior = {"category": "prepared", "record": {"correction_id": "old", "incorrect_rule": "bad"}}
    current = {"category": "search", "record": {"correction_id": "new", "incorrect_rule": "bad2"}}
    context.evidence["NAME0"]["mandatory_negative_evidence"] = [prior]
    context.discover_batch(lambda targets: {target: {"evidence": {"mandatory_negative_evidence": [current]}} for target in targets})
    assert context.evidence["NAME0"]["mandatory_negative_evidence"] == [prior, current]