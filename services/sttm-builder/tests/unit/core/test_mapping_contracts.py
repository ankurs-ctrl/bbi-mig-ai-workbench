import copy

import pytest

from app.core.mapping_contracts import optional_identifier, published_expression, valid_attribute_expression
from app.core.target_mapping_patterns import reuse_key_for_payload


@pytest.mark.parametrize("value", [None, "", "None", " null ", "undefined"])
def test_null_identity_falls_back_to_real_target(value):
    base = {"target_contract": {"logical_target_key": value, "target_fqn": "DB.TGT.HOUSEHOLD", "target_column": "OWNERID"}}
    other = copy.deepcopy(base)
    other["target_contract"]["target_fqn"] = "DB.TGT.ALERTS"
    assert optional_identifier(value) is None
    assert reuse_key_for_payload(base) != reuse_key_for_payload(other)


def test_shared_target_reuses_equivalent_recipes_but_not_literals_or_project_overrides():
    base = {"project_id": "firm-a", "scope": "client",
            "target_contract": {"target_fqn": "DB.TGT.HOUSEHOLD", "target_column": "NAME"},
            "mapping_recipe": {"mode": "complex", "expression": "CONCAT('HH-', c.NAME)", "source_dependencies": ["DB.A.CONTACTS.NAME"]}}
    other = copy.deepcopy(base)
    other["project_id"] = "firm-b"
    other["mapping_recipe"]["source_dependencies"] = ["DB.B.CONTACTS.NAME"]
    assert reuse_key_for_payload(base) == reuse_key_for_payload(other)
    other["mapping_recipe"]["expression"] = "CONCAT('hh-', c.NAME)"
    assert reuse_key_for_payload(base) != reuse_key_for_payload(other)
    other = copy.deepcopy(base)
    other["target_contract"]["contract_version"] = "v2"
    assert reuse_key_for_payload(base) != reuse_key_for_payload(other)
    other = copy.deepcopy(base)
    base["scope"] = other["scope"] = "project"
    other["project_id"] = "firm-b"
    assert reuse_key_for_payload(base) != reuse_key_for_payload(other)


def test_publication_prefers_sql_to_rule_labels():
    assert published_expression({"preprocessing_rule": "CAST", "expression": "CAST(c.ID AS VARCHAR)"}) == "CAST(c.ID AS VARCHAR)"
    assert published_expression({"rule": "Concatenate"}) == ""
    assert not valid_attribute_expression("SELECT ID FROM CONTACTS")
    assert not valid_attribute_expression("c.ID; DELETE FROM CONTACTS")
    assert valid_attribute_expression("CASE WHEN c.ID IS NULL THEN $Backup ELSE c.ID END")


def test_retrieval_diagnostics_distinguish_empty_and_failure():
    from app.core.learning_retrieval import LearningRetrievalService, _record_retrieval_error
    service = LearningRetrievalService.__new__(LearningRetrievalService)
    service.empty = lambda: []
    service.failed = lambda: (_record_retrieval_error(ValueError("private detail")) or [])
    assert service._retrieve_audited("empty", (), {}, False)[1]["status"] == "no_match"
    result, diagnostics = service._retrieve_audited("failed", (), {}, False)
    assert result == []
    assert diagnostics["status"] == "error"
    assert diagnostics["error_types"] == ["ValueError"]
    assert "private detail" not in str(diagnostics)


def test_repair_does_not_reactivate_legitimate_supersession():
    from scripts.plan_fir_identity_repair import plan
    base = {"PATTERN_ID": "hh", "STTM_ID": "1", "TARGET_TABLE": "DB.TGT.HOUSEHOLD",
            "STATUS": "inactive", "VALIDATION_STATUS": "published", "SUPERSEDED_BY": "alerts",
            "PATTERN_PAYLOAD": {"reuse_key": "bad", "target_contract": {
                "logical_target_key": "None", "target_fqn": "DB.TGT.HOUSEHOLD", "target_column": "OWNERID"}}}
    replacement = {**base, "PATTERN_ID": "alerts", "TARGET_TABLE": "DB.TGT.ALERTS", "STATUS": "active", "SUPERSEDED_BY": None}
    assert not any(item["pattern_id"] == "hh" for item in plan([base, replacement], []))
    proposals = plan([base, replacement], [base])
    assert next(item for item in proposals if item["pattern_id"] == "hh")["action"] == "restore_proven_cross_entity_supersession"
    replacement["TARGET_TABLE"] = base["TARGET_TABLE"]
    assert not any(item["pattern_id"] == "hh" for item in plan([base, replacement], [base]))


def test_repair_plan_is_idempotent_and_does_not_invent_lost_direct_expression():
    from scripts.plan_fir_identity_repair import plan
    row = {"PATTERN_ID": "hh", "STTM_ID": "1", "TARGET_TABLE": "DB.TGT.HOUSEHOLD",
           "STATUS": "active", "VALIDATION_STATUS": "published", "SUPPORT_COUNT": 2,
           "PATTERN_PAYLOAD": {"reuse_key": "bad", "support_keys": ["sttm:1", "sttm:2"],
                               "target_contract": {"logical_target_key": "None", "target_fqn": "DB.TGT.HOUSEHOLD", "target_column": "NAME"},
                               "mapping_recipe": {"mode": "direct", "source_dependencies": ["DB.SRC.CONTACTS.NAME"]}}}
    proposals = plan([row], [row])
    assert len(proposals) == 1
    assert proposals[0]["restore_expression_from_published"] is False
    assert proposals[0]["support_keys"] == ["sttm:1", "sttm:2"]
    repaired = {**row, "PATTERN_PAYLOAD": proposals[0]["proposed_payload"]}
    assert plan([repaired], [row]) == []


def test_repair_requires_original_column_and_cannot_restore_cross_schema_same_entity():
    from scripts.plan_fir_identity_repair import plan
    row = {"PATTERN_ID": "hh", "STTM_ID": "1", "TARGET_TABLE": "DB.TGT.HOUSEHOLD", "TARGET_COLUMN": "OWNERID",
           "STATUS": "inactive", "VALIDATION_STATUS": "published", "SUPERSEDED_BY": "new",
           "PATTERN_PAYLOAD": {"reuse_key": "bad", "target_contract": {
               "logical_target_key": "None", "target_fqn": "DB.TGT.HOUSEHOLD", "target_column": "OWNERID"}}}
    replacement = {**row, "PATTERN_ID": "new", "TARGET_TABLE": "OTHER.TGT.HOUSEHOLD"}
    assert plan([row, replacement], [row]) == []
    replacement["TARGET_TABLE"] = "DB.TGT.ALERTS"
    assert plan([row, replacement], [{**row, "TARGET_COLUMN": "NAME"}]) == []