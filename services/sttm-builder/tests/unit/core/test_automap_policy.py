from copy import deepcopy

from app.core.automap_policy import POLICY_VERSION, evidence_route, focused_learning, semantic_projection


def test_preparation_does_not_guess_driver_or_join_internal_lineage():
    from app.core.automap_policy import source_preparation_issues
    context = {"workspace_context": {"driving_relation_id": "base"}, "relation_graph": {
        "nodes": [{"relation_id": "base"}, {"relation_id": "derived", "base_relation_ids": ["base"]}], "edges": []}}
    assert source_preparation_issues(context)[0]["relations"] == ["derived"]
    assert source_preparation_issues(context)[0]["severity"] == "warning"
    context["relation_graph"]["edges"] = [{"left_relation_id": "base", "right_relation_id": "derived", "conditions": [{"left_column": "ID", "right_column": "ID"}]}]
    assert source_preparation_issues(context) == []
    context["workspace_context"] = {}
    assert source_preparation_issues(context)[0]["code"] == "DRIVER_UNRESOLVED"


def test_diagnostics_keep_safe_failure_identifiers_without_payloads():
    from app.core.automap_policy import retrieval_diagnostic_summary
    result = retrieval_diagnostic_summary({"status": "degraded", "route": "search", "query": "private",
        "errors": [{"service": "D.S.SEARCH", "error_type": "SearchUnavailableError", "http_status": 403,
                    "error_code": "390112", "request_id": "request-1", "token": "secret", "message": "private"},
                   "raw private exception", {"error_code": "unsafe secret value"}]})
    assert result == {"status": "degraded", "route": "search", "errors": [{
        "service": "D.S.SEARCH", "error_type": "SearchUnavailableError", "http_status": 403,
        "error_code": "390112", "request_id": "request-1"}]}
    assert retrieval_diagnostic_summary(None) == {}


def test_mandatory_diagnostics_survive_repeated_focusing_without_fabrication():
    for status in ("available", "no_match", "error", "unknown"):
        learning = {"retrieval_diagnostics": {"correction_history": {"status": status},
                    "project_context": {"status": "available"}, "optional": None}}
        focused = focused_learning(learning)
        assert focused["retrieval_diagnostics"]["correction_history"]["status"] == status
        assert focused_learning(focused) == focused
    assert "retrieval_diagnostics" not in focused_learning({})


def test_positive_legacy_candidates_never_bypass_canonical_admission():
    original = {"target_mapping_patterns": [{"pattern_id": "draft"},
                {"pattern_id": "contradicted", "contradiction_count": 1}],
                "semantic_version_learnings": [{"summary": "irrelevant"}],
                "linked_mapping_ids": ["published"], "correction_history": [{"correction_id": "wrong"}]}
    saved = deepcopy(original)
    result = focused_learning(original)
    assert result["automap_policy_version"] == POLICY_VERSION
    assert "target_mapping_patterns" not in result
    assert "semantic_version_learnings" not in result
    assert result["mandatory_negative_evidence"][0]["record"]["pattern_id"] == "contradicted"
    assert result["correction_history"] == original["correction_history"]
    assert evidence_route(result)["mode"] == "selected_precedent"
    assert original == saved


def test_unlinked_route_uses_search_and_semantics_preserve_constraints():
    assert evidence_route({})["mode"] == "search"
    original = {"business_meaning": "Billing only", "data_type": "TEXT", "null_behavior": "Unknown",
                "relationships": [{"validated": False}], "statistics": {"row_count": 123},
                "expression": "COALESCE(a.X, $FirmID)", "sample_values": ["private"]}
    result = semantic_projection(original)
    assert "statistics" not in result and result["sample_values"] == ["private"]
    assert result["relationships"] == [{"validated": False}]
    assert result["expression"] == original["expression"]
    assert original["sample_values"] == ["private"]


def test_positive_limit_is_shared_across_channels_and_negatives_do_not_compete():
    from app.core.automap_policy import select_positive_evidence
    categories = {"canonical_target_mapping_patterns": [{"pattern": {"pattern_id": str(index), "validation_status": "published",
        "confidence": .9, "support_count": index}, "compatibility_tier": 1} for index in range(100)],
        "search_hydrated_evidence": [{"knowledge_id": "new-incompatible", "validation_status": "validated", "compatibility_tier": 9},
                                    {"knowledge_id": "correction", "incorrect_source": ["bad.X"]}]}
    selected = select_positive_evidence(categories, limit=1)
    assert len(selected["canonical_target_mapping_patterns"]) == 1
    assert selected["canonical_target_mapping_patterns"][0]["pattern"]["pattern_id"] == "99"
    assert "search_hydrated_evidence" not in selected
    assert len(selected["mandatory_negative_evidence"]) == 1
    assert select_positive_evidence(selected, limit=1) == selected


def test_validated_recency_uses_dates_not_missing_or_replay_update_time():
    from app.core.automap_policy import select_positive_evidence
    records = [{"pattern": {"pattern_id": identity, "validation_status": "published", "updated_at": replay,
                           "provenance": {"validated_at": validated}}} for identity, validated, replay in (
        ("missing", "", "2099-01-01"), ("older", "2026-01-01T00:00:00Z", "2099-01-01"),
        ("newest", "2026-02-01T00:00:00+00:00", "2026-02-01"))]
    result = select_positive_evidence({"canonical_target_mapping_patterns": records}, limit=1)
    assert result["canonical_target_mapping_patterns"][0]["pattern"]["pattern_id"] == "newest"