from copy import deepcopy

import pytest

from app.core.learning_evidence import capture_attributes, capture_evidence_ids
from app.core.mapping_search import MappingSearchService


def receipt(stage="published"):
    return {"contract_version": "mapping_evidence_v1", "stage": stage,
            "project_id": "p", "sttm_id": "m", "snapshot_id": "snap",
            "event_id": "event", "version_id": "version", "actor_id": "user",
            "validation_receipt_id": "receipt"}


@pytest.mark.parametrize("stage", ["published", "accepted", "corrected", "validated"])
def test_durable_bound_evidence_is_roundtrip_readable(stage):
    attributes = {"target_column": "NAME", "expression": "a.NAME", "learning_evidence": receipt(stage)}
    original = deepcopy(attributes)
    owner = {"project_id": "p", "sttm_id": "m"}
    captured = capture_attributes(attributes, owner)
    assert captured["trust_stage"] == stage
    assert attributes == original
    assert capture_attributes(captured, owner) == captured
    row = {"TRUST_STAGE": stage, "ATTRIBUTES": captured, "ENTITY_IDS": owner}
    assert MappingSearchService._eligible("agent_learning", row, "p", "m", "D.S.T")
    assert capture_evidence_ids(captured) == ["event", "receipt", "snap", "version"]


@pytest.mark.parametrize("attributes", [
    {"outcome": "published", "confidence": 1}, {"trust_stage": "validated"},
    {"learning_evidence": {**receipt(), "project_id": "foreign"}},
    {"learning_evidence": {**receipt(), "version_id": None}},
    {"learning_evidence": {**receipt("accepted"), "actor_id": None}},
    {"learning_evidence": {**receipt("validated"), "validation_receipt_id": None}},
    {"learning_evidence": {**receipt(), "event_id": None}},
])
def test_claims_without_durable_authority_remain_observations(attributes):
    captured = capture_attributes(attributes, {"project_id": "p", "sttm_id": "m"})
    assert captured["trust_stage"] == "observation"
    assert capture_evidence_ids(captured) == []
    assert MappingSearchService._eligible("agent_learning", {
        "ENTITY_IDS": {"project_id": "p", "sttm_id": "m"},
        "TRUST_STAGE": "published", "ATTRIBUTES": captured,
    }, "p", "m", "D.S.T") is None


def test_changed_rows_exclude_unrelated_rows_and_confidence_churn():
    from app.core.learning_evidence import changed_mapping_rows
    previous = {"mapping_rows": [
        {"target_column": "ID", "source_columns": ["a.ID"], "confidence": .7},
        {"target_column": "NAME", "expression": "a.NAME", "manually_saved": False},
    ]}
    current = deepcopy(previous)
    current["mapping_rows"][0]["confidence"] = 1
    current["mapping_rows"][1].update(expression="TRIM(a.NAME)", manually_saved=True)
    assert [row["target_column"] for row in changed_mapping_rows(current, previous)] == ["NAME"]


@pytest.mark.parametrize("blocker", [
    {"manually_edited_after_auto_map": True},
    {"draft_issues": [{"severity": "error", "code": "missing_project_value"}]},
])
def test_invalid_manual_ownership_never_becomes_acceptance_when_status_changes(blocker):
    from app.core.learning_evidence import manual_mapping_decisions, requires_learning_projection
    snapshot = {"snapshot_id": "snapshot", "mapping_rows": [{"target_column": "ID", "source_columns": ["a.ID"],
        "manually_saved": True, "status": "MAPPED", **blocker}]}
    assert manual_mapping_decisions(snapshot, None, project_id="p", sttm_id="m", actor_id="u") == []
    assert not requires_learning_projection(snapshot, None, project_id="p", sttm_id="m", actor_id="u")


def test_trusted_row_identity_matches_read_only_snowflake_sha256_probe():
    from app.core.learning_evidence import captured_learning_key
    attributes = {"trust_stage": "published", "target_column": "NAME",
                  "learning_evidence": {"project_id": "p", "sttm_id": "m", "event_id": "event"}}
    assert captured_learning_key("SOURCE_MAPPING", "column_mapping", attributes) == (
        "95423a5db7739cfb5288e0aca757442b4c67524a01731cdf69051c552f1ab360")