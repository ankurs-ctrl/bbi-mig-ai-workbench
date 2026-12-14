from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.mapping_sql import MappingSqlService
from app.core.project_service import ProjectService
from app.core.saved_mapping_validation import has_new_validation_request, validate_saved_mapping


def snapshot():
    return {"snapshot_id": "saved", "target_table": {"database": "D", "schema": "S", "table": "T"},
            "driving_relation_id": "a", "relation_graph": {"nodes": [{"relation_id": "a", "alias": "a",
                "kind": "PHYSICAL_TABLE", "table": {"database": "D", "schema": "S", "table": "A"},
                "output_columns": [{"name": "NAME", "data_type": "TEXT"}]}]},
            "mapping_rows": [{"target_column": "NAME", "source_columns": ["a.NAME"], "rule": "Direct", "status": "MAPPED"},
                             {"target_column": "MISSING", "status": "UNMAPPED"}],
            "validation_history": [{"kind": "mapping_sql_validation", "valid": True, "signature": "client-marker"}],
            "compiled_mapping_preview_sql": "SELECT invalid FROM missing", "filters": {}}


@pytest.mark.parametrize('status', ['MAPPED', 'UNMAPPED', 'NEEDS_VALIDATION', 'VALIDATION_FAILED'])
def test_populated_invalid_rows_cannot_hide_behind_completeness_or_legacy_status(status):
    value = snapshot()
    value['mapping_rows'].append({'target_column': 'INVALID', 'source_columns': ['a.MISSING'],
                                 'rule': 'Direct', 'status': status})
    session = Mock()
    with pytest.raises(ValueError):
        validate_saved_mapping(value, project_id='p', compiler=MappingSqlService(session=session, analyst_client=None), project_attributes=[])
    session.sql.assert_not_called()


def test_browser_marker_only_triggers_new_check_not_replay():
    value = snapshot()
    assert has_new_validation_request(value, None)
    assert not has_new_validation_request(value, deepcopy(value))
    value["validation_history"][0]["valid"] = False
    assert not has_new_validation_request(value, None)


def test_real_compiler_explains_exact_saved_rows_not_client_sql():
    value = snapshot()
    original = deepcopy(value)
    session = Mock()
    compiler = MappingSqlService(session=session, analyst_client=None)
    result = validate_saved_mapping(value, project_id="p", compiler=compiler, project_attributes=[])
    sql = session.sql.call_args.args[0]
    assert sql.startswith("EXPLAIN USING TEXT ")
    assert "missing" not in sql and "invalid" not in sql
    assert result["target_columns"] == ["NAME"]
    assert result["validation_kind"] == "snowflake_explain"
    assert result["business_correctness_verified"] is False
    assert len(result["contract_hash"]) == len(result["sql_hash"]) == 64
    assert value == original


def test_validation_failure_prevents_any_trusted_projection():
    service = ProjectService.__new__(ProjectService)
    service._session = Mock()
    service._session.sql.side_effect = RuntimeError("EXPLAIN denied")
    service._settings = None
    service.list_project_attributes = Mock(return_value=[])
    service._record_fir = Mock()
    service._knowledge_projector = Mock()
    with pytest.raises(RuntimeError, match="EXPLAIN denied"):
        service._project_validated_mapping(project_id="p", sttm_id="m", snapshot=snapshot(), user_id="u")
    service._record_fir.assert_not_called()
    service._knowledge_projector.project.assert_not_called()


def test_persisted_compiler_receipt_precedes_row_only_promotion():
    service = ProjectService.__new__(ProjectService)
    service._session = Mock()
    service._settings = None
    service.list_project_attributes = Mock(return_value=[])
    service._record_fir = Mock(return_value="actual-event-id")
    service._knowledge_projector = Mock()
    service._record_target_mapping_patterns = Mock()
    service._project_validated_mapping(project_id="p", sttm_id="m", snapshot=snapshot(), user_id="u")
    event = service._record_fir.call_args.kwargs
    projection = service._knowledge_projector.project.call_args.kwargs
    assert event["event_type"] == "mapping.compiler_validated"
    assert event["payload"]["target_columns"] == ["NAME"]
    assert projection["evidence"]["event_id"] == "actual-event-id"
    assert projection["evidence"]["validation_receipt_id"] == "actual-event-id"
    assert projection["evidence"]["stage"] == "validated" and projection["rows_only"]
    assert [row["target_column"] for row in projection["snapshot"]["mapping_rows"]] == ["NAME"]
    service._record_fir.side_effect = RuntimeError("receipt write failed")
    service._knowledge_projector.reset_mock()
    with pytest.raises(RuntimeError, match="receipt write failed"):
        service._project_validated_mapping(project_id="p", sttm_id="m", snapshot=snapshot(), user_id="u")
    service._knowledge_projector.project.assert_not_called()


def test_missing_snapshot_disconnected_sources_and_removed_values_fail_closed():
    value = snapshot()
    session = Mock()
    compiler = MappingSqlService(session=session, analyst_client=None)
    with pytest.raises(ValueError, match="persisted snapshot"):
        validate_saved_mapping({**value, "snapshot_id": None}, project_id="p", compiler=compiler, project_attributes=[])
    value["mapping_rows"][0].update(id="row", mapping_mode="attribute", constant_value="$FirmID",
        attribute_name="FirmID", value_binding_ids=["old-binding"], source_columns=[])
    value["relation_graph"]["value_bindings"] = [{"binding_id": "value:row", "value": "$FirmID",
        "resolved_value": "obsolete", "is_placeholder": True}]
    with pytest.raises(ValueError):
        validate_saved_mapping(value, project_id="p", compiler=compiler, project_attributes=[])
    session.sql.assert_not_called()
    current = SimpleNamespace(attribute_name="FirmID", attribute_value="current", attribute_type="TEXT")
    result = validate_saved_mapping(value, project_id="p", compiler=compiler, project_attributes=[current])
    assert result["target_columns"] == ["NAME"]
    assert "current" in session.sql.call_args.args[0] and "obsolete" not in session.sql.call_args.args[0]