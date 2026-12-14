from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.learning_evidence import capture_attributes, mapping_decision, manual_mapping_decisions
from app.core.learning_receipts import receipt_matches, verify_receipts
from app.core.agent_learning_service import AgentLearningService


def captured():
    owner = {"project_id": "p", "sttm_id": "m"}
    snapshot = {"snapshot_id": "saved", "mapping_rows": [
        {"target_column": "NAME", "source_columns": ["a.NAME"], "expression": "TRIM(a.NAME)",
         "status": "MAPPED", "manually_saved": True}]}
    decision = manual_mapping_decisions(snapshot, None, **owner, actor_id="actor")[0]
    receipt = decision["receipt"]
    attributes = capture_attributes({"target_column": "NAME", "canonical_decision": decision["after"],
                                     "source_columns": ["a.NAME"], "expression": "TRIM(a.NAME)",
                                     "learning_evidence": receipt}, owner)
    event = {"EVENT_ID": receipt["event_id"], "EVENT_TYPE": "mapping.accepted", "USER_ID": "actor",
             "SNAPSHOT_ID": "saved", "PROJECT_ID": "p", "STTM_ID": "m", "SNAPSHOT_PAYLOAD": snapshot,
             "EVENT_PAYLOAD": {"learning_evidence": receipt, "target_column": "NAME",
                               "after": decision["after"], "before": None}}
    return attributes, owner, event


def test_actual_capture_round_trips_through_durable_authority():
    attributes, owner, event = captured()
    assert receipt_matches(attributes, owner, event)
    session = Mock()
    session.sql.return_value.collect.return_value = [SimpleNamespace(as_dict=lambda: event)]
    settings = SimpleNamespace(qualify_metadata_object_name=lambda name: f"D.S.{name}")
    assert verify_receipts(session, settings, [("learning", attributes, owner)]) == {"learning"}
    assert session.sql.call_args.kwargs["params"] == [event["EVENT_ID"]]


@pytest.mark.parametrize("field,value", [
    ("EVENT_ID", "invented"), ("PROJECT_ID", "foreign"), ("STTM_ID", "foreign"),
    ("USER_ID", "other"), ("SNAPSHOT_ID", "foreign"), ("EVENT_TYPE", "sql.validation_passed"),
    ("RUNTIME_SUPPRESSED", True), ("EVENT_PAYLOAD", {}), ("SNAPSHOT_PAYLOAD", {}),
])
def test_receipt_claim_does_not_establish_its_own_authority(field, value):
    attributes, owner, event = captured()
    event[field] = value
    assert not receipt_matches(attributes, owner, event)


def test_same_event_cannot_authorize_a_different_expression_or_target():
    attributes, owner, event = captured()
    attributes["canonical_decision"]["expression"] = "a.BAD"
    assert not receipt_matches(attributes, owner, event)
    attributes, owner, event = captured()
    attributes["target_column"] = "OTHER"
    assert not receipt_matches(attributes, owner, event)
    attributes, owner, event = captured()
    attributes["expression"] = "a.BAD"
    assert not receipt_matches(attributes, owner, event)


def test_writer_rejects_fabricated_receipt_before_learning_merge():
    attributes, owner, event = captured()
    settings = SimpleNamespace(snowflake_database="D", snowflake_schema="S", qualify_metadata_object_name=lambda name: f"D.S.{name}")
    session = Mock()
    session.sql.return_value.collect.return_value = []
    with pytest.raises(ValueError, match="durable capture authority"):
        AgentLearningService(session, settings).record_learning("SOURCE_MAPPING", "column_mapping", "claim",
                                                               attributes, entity_ids=owner, strict=True)
    assert session.sql.call_count == 1
    assert session.sql.call_args.args[0].startswith("SELECT")


def test_compiler_receipt_requires_exact_hash_and_target_coverage():
    attributes, owner, event = captured()
    receipt = attributes["learning_evidence"]
    receipt.update(stage="validated", validation_receipt_id=event["EVENT_ID"], contract_hash="contract", sql_hash="sql")
    event["EVENT_TYPE"] = "mapping.compiler_validated"
    event["EVENT_PAYLOAD"] = {"validation_kind": "snowflake_explain", "target_columns": ["NAME"],
                              "contract_hash": "contract", "sql_hash": "sql"}
    assert receipt_matches(attributes, owner, event)
    event["EVENT_PAYLOAD"]["target_columns"] = ["OTHER"]
    assert not receipt_matches(attributes, owner, event)


def test_acceptance_cannot_be_reused_for_another_saved_row():
    attributes, owner, event = captured()
    other = {**event["SNAPSHOT_PAYLOAD"]["mapping_rows"][0], "target_column": "OTHER"}
    event["SNAPSHOT_PAYLOAD"]["mapping_rows"].append(other)
    attributes["target_column"] = "OTHER"
    assert not receipt_matches(attributes, owner, event)


def test_negative_receipt_cannot_be_rebound_to_a_different_population():
    from app.core.learning_evidence import correction_scope_hash
    attributes, owner, event = captured()
    receipt = attributes["learning_evidence"]
    receipt["stage"] = "corrected"
    event["EVENT_TYPE"] = "mapping.corrected"
    before = {**attributes["canonical_decision"], "expression": "a.NAME"}
    scope = correction_scope_hash(event["SNAPSHOT_PAYLOAD"])
    attributes.update(incorrect_decision=before, scope_hash=scope)
    event["EVENT_PAYLOAD"].update(before=before, scope_hash=scope, learning_evidence=deepcopy(receipt))
    assert receipt_matches(attributes, owner, event)
    attributes["scope_hash"] = "different-population"
    assert not receipt_matches(attributes, owner, event)


def test_applied_draft_validates_then_retrieves_the_same_expression_and_origin():
    from app.core.config import Settings
    from app.core.learning_evidence import durable_event_id
    from app.core.mapping_knowledge_projector import MappingKnowledgeProjector
    from app.core.mapping_search import MappingSearchService
    from app.core.project_service import ProjectService
    from app.core.saved_mapping_validation import has_new_validation_request
    from tests.unit.core.test_saved_mapping_validation import snapshot as saved_snapshot

    owner = {"project_id": "p", "sttm_id": "m"}
    settings = Settings(SNOWFLAKE_DATABASE="D", SNOWFLAKE_SCHEMA="S")
    snapshot = saved_snapshot()
    origin = {"kind": "assistant_apply", "requestId": "proposal", "artifactType": "transformation_rules"}
    snapshot["mapping_rows"][0].update(id="row", rule="Custom", expression="TRIM(a.NAME)",
                                      learning_origin=origin, manually_saved=False)
    captured_rows = []
    recorder = Mock()
    recorder.record_learning.side_effect = lambda **kwargs: captured_rows.append(kwargs)
    projector = MappingKnowledgeProjector(recorder)
    projector.project(**owner, snapshot=snapshot, outcome="workspace.autosaved", user_id="actor", rows_only=True)
    assert all(item["attributes"]["trust_stage"] == "observation" for item in captured_rows)
    assert manual_mapping_decisions(snapshot, None, **owner, actor_id="actor") == []
    captured_rows.clear()
    events = []
    def capture_event(**kwargs):
        event_id = durable_event_id(kwargs["event_type"], kwargs["request_id"])
        events.append({"EVENT_ID": event_id, "EVENT_TYPE": kwargs["event_type"], "USER_ID": kwargs["user_id"],
                       "SNAPSHOT_ID": snapshot["snapshot_id"], "PROJECT_ID": "p", "STTM_ID": "m",
                       "SNAPSHOT_PAYLOAD": deepcopy(snapshot), "EVENT_PAYLOAD": kwargs["payload"]})
        return event_id
    service = ProjectService.__new__(ProjectService)
    service._settings = settings
    service._session = Mock()
    service.list_project_attributes = Mock(return_value=[])
    service._record_fir = capture_event
    service._knowledge_projector = projector
    service._record_target_mapping_patterns = Mock()
    service._project_validated_mapping(**owner, snapshot=snapshot, user_id="actor")
    assert len(captured_rows) == 2
    for item in captured_rows:
        assert receipt_matches(item["attributes"], item["entity_ids"], events[0])
        assert item["attributes"]["learning_origin"] == origin
    restored = deepcopy(snapshot)
    assert not has_new_validation_request(restored, snapshot)
    row = captured_rows[1]
    session = Mock()
    stored = {"LEARNING_ID": "learning", "STATUS": "active", "TRUST_STAGE": "validated",
              "ATTRIBUTES": row["attributes"], "ENTITY_IDS": row["entity_ids"]}
    session.sql.return_value.collect.side_effect = [[SimpleNamespace(as_dict=lambda: stored)],
                                                   [SimpleNamespace(as_dict=lambda: events[0])]]
    diagnostic = {"canonical_read_count": 0, "rejected_ids": [], "errors": []}
    results = MappingSearchService(session, settings)._hydrate(
        {"learning": {"kind": "agent_learning", "targets": ["NAME"]}}, "p", "m", "D.S.T", diagnostic)
    assert len(results) == 1 and not diagnostic["errors"]
    assert results[0]["payload"]["expression"] == "TRIM(a.NAME)"
    assert results[0]["payload"]["learning_origin"] == origin