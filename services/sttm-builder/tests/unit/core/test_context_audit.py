import copy
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from app.core.context_audit import attach_citations, payload_audit


def _representative_request(project="firm-a"):
    # Synthetic shape of the audited run, not a copy of customer data or SQL.
    return {
        "context": {
            "project_id": project,
            "semantic_bundle_id": "synthetic-bundle",
            "semantic_context": [
                {"table": f"SOURCE_{index}", "semantic_model": {"attributes": [
                    {"name": "NAME", "business_meaning": "PRIVATE SAMPLE"},
                ]}} for index in range(21)
            ],
            "learning_context": {
                "target_mapping_patterns": [{"pattern_id": f"pattern-{index}"} for index in range(93)],
                "retrieval_diagnostics": {"fir_learnings": {"status": "error"}},
            },
            "relation_graph": {"value_bindings": [{"value": "PRIVATE FIRM VALUE"}]},
        },
        "data": {"attributes": [{"target_attribute": f"TARGET_{index}"} for index in range(37)]},
    }


def test_audit_distinguishes_prepared_and_sent_evidence_without_values():
    prepared = _representative_request()
    sent = copy.deepcopy(prepared)
    sent["context"]["learning_context"]["target_mapping_patterns"] = [{"pattern_id": "pattern-7"}]
    sent["context"]["semantic_context"] = sent["context"]["semantic_context"][:2]
    text = json.dumps(sent)
    audit = payload_audit(prepared, text, stage="emergency")
    patterns = audit["evidence"]["target_mapping_patterns"]
    assert patterns["retrieved_count"] == 93
    assert patterns["sent_ids"] == ["pattern-7"]
    assert len(patterns["excluded_ids"]) == 92
    assert audit["semantic_item_count"] == 2
    assert audit["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert audit["evidence"]["fir_learnings"]["retrieval_status"] == "error"
    assert "PRIVATE" not in json.dumps(audit)
    attach_citations(audit, {"used_pattern_ids": ["pattern-7", "invented"]})
    assert patterns["cited_ids"] == ["pattern-7"]
    assert audit["unverified_citation_ids"] == ["invented"]


def test_audit_is_invocation_local_and_does_not_mutate_prepared_context():
    prepared = _representative_request()
    before = copy.deepcopy(prepared)
    with ThreadPoolExecutor(max_workers=2) as executor:
        audits = list(executor.map(lambda index: payload_audit(
            prepared, json.dumps(_representative_request(f"firm-{index}")),
        ), range(2)))
    assert audits[0]["sha256"] != audits[1]["sha256"]
    assert prepared == before
    assert audits[0]["evidence"] is not audits[1]["evidence"]


def test_nested_pattern_keeps_identity_after_compaction():
    prepared = _representative_request()
    prepared["context"]["learning_context"]["target_mapping_patterns"] = [
        {"pattern": {"pattern_id": "published-1", "business_rationale": "long prose"}},
    ]
    sent = copy.deepcopy(prepared)
    del sent["context"]["learning_context"]["target_mapping_patterns"][0]["pattern"]["business_rationale"]
    patterns = payload_audit(prepared, json.dumps(sent))["evidence"]["target_mapping_patterns"]
    assert patterns["sent_ids"] == ["published-1"]
    assert patterns["excluded_ids"] == []


def test_audit_detects_lost_semantic_field_without_logging_its_value():
    prepared = _representative_request()
    sent = copy.deepcopy(prepared)
    sent["context"]["semantic_context"][0]["semantic_model"]["attributes"][0].pop("business_meaning")
    audit = payload_audit(prepared, json.dumps(sent))
    coverage = next(item for item in audit["semantic_field_coverage"] if item["identity"] == "SOURCE_0:NAME")
    assert coverage["missing_or_changed_fields"] == ["business_meaning"]
    assert "PRIVATE SAMPLE" not in json.dumps(audit)


def test_exact_factored_column_semantics_are_counted_as_sent():
    prepared = _representative_request()
    sent = copy.deepcopy(prepared)
    sent["context"]["column_semantic_records"] = {"shared": {"name": "NAME", "business_meaning": "PRIVATE SAMPLE"}}
    sent["context"]["semantic_context"][0]["semantic_model"]["attributes"] = [{"name": "NAME", "semantic_record_id": "shared"}]
    audit = payload_audit(prepared, json.dumps(sent))
    coverage = next(item for item in audit["semantic_field_coverage"] if item["identity"] == "SOURCE_0:NAME")
    assert coverage["missing_or_changed_fields"] == []


def test_outbound_json_is_independent_of_dictionary_insertion_order():
    from app.core.agent_payload_budget import _json_text
    first = {"context": {"z": 1, "a": {"last": 2, "first": 3}}, "data": {"attributes": []}}
    second = {"data": {"attributes": []}, "context": {"a": {"first": 3, "last": 2}, "z": 1}}
    assert _json_text(first) == _json_text(second)


def test_factor_graph_does_not_discard_legacy_full_predicate():
    from app.core.agent_payload_budget import _factor_selected_graph_context
    left = {"database": "DB", "schema": "S", "table": "A"}
    right = {**left, "table": "B"}
    relation = {"left_table": left, "right_table": right, "join_type": "LEFT", "conditions": [],
                "sql_predicate": "a.ID=b.ID OR b.ID IS NULL"}
    context = {"relationships": [relation], "relation_graph": {
        "nodes": [{"relation_id": "a", "table": left}, {"relation_id": "b", "table": right}],
        "edges": [{"edge_id": "e", "left_relation_id": "a", "right_relation_id": "b", "join_type": "LEFT", "conditions": []}],
    }}
    _factor_selected_graph_context(context)
    assert context["relationships"] == [relation]


def test_factored_lineage_is_expanded_for_audit():
    prepared = _representative_request()
    attribute = prepared["context"]["semantic_context"][0]["semantic_model"]["attributes"][0]
    attribute["source_columns"] = ["DB.S.T.COL"]
    sent = copy.deepcopy(prepared)
    sent["context"]["source_scopes"] = {"scope1": ["DB.S.T.COL"]}
    sent["context"]["semantic_context"][0]["semantic_model"]["attributes"][0]["source_columns"] = {"source_scope_id": "scope1"}
    coverage = payload_audit(prepared, json.dumps(sent))["semantic_field_coverage"]
    assert next(item for item in coverage if item["identity"] == "SOURCE_0:NAME")["missing_or_changed_fields"] == []


def test_prompt_capture_is_off_by_default_and_requires_owner():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app.core.sttm_builder import STTMBuilderService

    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace(agent_prompt_artifact_capture=False)
    service._conversation_memory = Mock()
    request = SimpleNamespace(actor=None)
    audit = {}
    service._capture_prompt_artifact(request, [], audit)
    service._conversation_memory.record_agent_artifact.assert_not_called()
    service._settings.agent_prompt_artifact_capture = True
    service._capture_prompt_artifact(request, [], audit)
    assert audit["capture_status"] == "excluded_missing_owner"
    service._conversation_memory.record_agent_artifact.assert_not_called()