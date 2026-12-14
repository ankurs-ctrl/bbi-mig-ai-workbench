from types import SimpleNamespace

import pytest

from app.core.automap_policy import POLICY_VERSION
from app.core.exceptions import ContextPrecedentUnavailableError
from app.core.learning_retrieval import LearningRetrievalService
from app.core.sttm_builder import STTMBuilderService


def test_selective_preparation_loads_links_corrections_and_small_project_authority():
    service = LearningRetrievalService.__new__(LearningRetrievalService)
    calls = []
    service._get_link_scope = lambda **kwargs: {"project_ids": [], "sttm_ids": [], "explanations": [], "errors": []}
    service._get_mapping_precedents = lambda **kwargs: calls.append("precedents") or []
    service._retrieve_audited = lambda method, args, kwargs, leased: (
        calls.append(method) or [], {"status": "no_match"})
    result = service.get_auto_map_context(project_id="2301", sttm_id="9601", target_columns=["NAME"])
    assert result.automap_policy_version == POLICY_VERSION
    assert calls == ["precedents", "_get_correction_history", "_get_auto_map_project_context"]
    assert result.semantic_version_learnings == []


def test_selected_missing_precedent_is_not_replaced_by_search():
    service = LearningRetrievalService.__new__(LearningRetrievalService)
    service._get_link_scope = lambda **kwargs: {"project_ids": [], "sttm_ids": ["selected"], "explanations": []}
    service._get_mapping_precedents = lambda **kwargs: []
    with pytest.raises(ContextPrecedentUnavailableError):
        service.get_auto_map_context(project_id="2301", sttm_id="9601", target_columns=["NAME"])


def test_current_value_read_failure_cannot_fall_back_to_browser_authority():
    from unittest.mock import Mock
    from app.core.config import Settings
    from app.schema.sttm_builder import RelationGraphContext
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = Settings(AUTOMAP_CONTEXT_RETRIEVAL_V1=True)
    service._session = Mock()
    service._session.sql.side_effect = RuntimeError("unavailable")
    graph = RelationGraphContext(value_bindings=[{"binding_id": "firm", "value": "$FirmID",
        "is_placeholder": True, "resolved_value": "stale", "resolution_status": "project_attribute"}])
    with pytest.raises(ContextPrecedentUnavailableError, match="Authoritative project Values"):
        service._with_project_firm_values(graph, "p")


def test_covered_selected_precedent_never_calls_search():
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace()
    precedent = SimpleNamespace(precedent_sttm_id="selected", compatibility="exact", mappings=[{"target_column": "NAME"}])
    req = SimpleNamespace(context=SimpleNamespace(source_tables=[], target_table=SimpleNamespace(qualified_name="D.S.T"),
        learning_context=SimpleNamespace(linked_project_ids=[], linked_mapping_ids=["selected"], mapping_precedents=[precedent])))
    result = service._discover_auto_map_batch_evidence(req, ["NAME"])
    assert result["NAME"]["diagnostics"]["route"] == "selected_precedent"


def test_focused_preparation_hashes_final_authority_and_freezes_values():
    from unittest.mock import Mock
    from app.schema.sttm_builder import LearningContext, STTMBuilderEnvelopeRequest
    from tests.unit.core.test_automap_retrieval import payload
    value = payload(description_size=0)
    value["context"].pop("learning_context")
    req = STTMBuilderEnvelopeRequest.model_validate(value)
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace(automap_context_retrieval_v1=True)
    service._learning_service = SimpleNamespace(get_auto_map_context=Mock(return_value=LearningContext(automap_policy_version=POLICY_VERSION)))
    service._with_project_firm_values = Mock(side_effect=lambda graph, project: graph)
    prepared = service._with_learning_context(req)
    assert prepared.context.prepared_context_hash
    assert service._with_learning_context(prepared) is prepared
    assert service._with_project_firm_values.call_count == 1
    changed = prepared.model_copy(update={"context": prepared.context.model_copy(update={"mapping_intent": {"new": True}})})
    assert service._with_learning_context(changed).context.prepared_context_hash != prepared.context.prepared_context_hash


def test_project_only_precedent_link_expands_scoped_published_mappings():
    from unittest.mock import Mock
    from app.schema.sttm_builder import MappingPrecedentContext
    service = LearningRetrievalService.__new__(LearningRetrievalService)
    service._settings = SimpleNamespace(qualify_table_name=lambda name: name)
    service._session = SimpleNamespace(sql=Mock(return_value=SimpleNamespace(collect=lambda: [
        SimpleNamespace(as_dict=lambda: {"STTM_ID": "selected", "PROJECT_ID": "parent"})])))
    service._get_link_scope = lambda **kwargs: {"project_ids": ["parent"], "sttm_ids": [],
        "explanations": [{"precedent_project_id": "parent", "knowledge_categories": ["all"]}]}
    service._get_mapping_precedents = Mock(return_value=[MappingPrecedentContext(precedent_sttm_id="selected")])
    service._retrieve_audited = lambda *args: ([], {"status": "no_match"})
    result = service.get_auto_map_context(project_id="current", sttm_id="map", target_columns=["NAME"], target_table="D.S.T")
    assert result.linked_mapping_ids == ["selected"]
    assert service._session.sql.call_args.kwargs["params"] == ["parent", "D.S.T"]
    assert service._get_mapping_precedents.call_args.kwargs["link_explanations"][-1]["knowledge_categories"] == ["all"]


def test_precedent_categories_match_actual_ui_contract_and_scrub_nested_firm_literals():
    from app.schema.sttm_builder import MappingPrecedentContext
    service = LearningRetrievalService.__new__(LearningRetrievalService)
    service._get_link_scope = lambda **kwargs: {"project_ids": [], "sttm_ids": ["selected"], "explanations": []}
    precedent = MappingPrecedentContext(precedent_sttm_id="selected", knowledge_categories=["column_mapping", "transformation", "relationship"],
        mappings=[{"target_column": "NAME", "preprocessing_rule": "TRIM(a.X)", "constant_value": "old-firm",
                   "condition": {"constant_value": "old-firm", "resolved_value": "old-firm"}}],
        relationships=[{"join_type": "LEFT"}], filters=[{"filter": "old"}], ctes=[{"sql_text": "old"}])
    service._get_mapping_precedents = lambda **kwargs: [precedent]
    service._retrieve_audited = lambda *args: ([], {"status": "no_match"})
    result = service.get_auto_map_context(project_id="current", sttm_id="map", target_columns=["NAME"])
    assert result.mapping_precedents[0].mappings[0]["preprocessing_rule"] == "TRIM(a.X)"
    assert result.mapping_precedents[0].relationships
    assert not result.mapping_precedents[0].filters and not result.mapping_precedents[0].ctes
    assert "old-firm" not in result.model_dump_json()


def test_focused_precedent_requires_canonical_published_snapshot():
    from unittest.mock import Mock
    service = LearningRetrievalService.__new__(LearningRetrievalService)
    service._settings = SimpleNamespace(qualify_table_name=lambda name: name)
    service._session = SimpleNamespace(sql=Mock(return_value=SimpleNamespace(collect=lambda: [
        SimpleNamespace(as_dict=lambda: {"STTM_ID": "selected", "PROJECT_ID": "parent", "STATUS": "PUBLISHED"})])))
    with pytest.raises(ContextPrecedentUnavailableError, match="canonical published"):
        service._get_mapping_precedents(linked_sttm_ids=["selected"], link_explanations=[],
                                        target_columns=["NAME"], require_published_snapshot=True)


def test_project_authority_is_one_bound_read_without_unrelated_mapping_history():
    from unittest.mock import Mock
    service = LearningRetrievalService.__new__(LearningRetrievalService)
    service._settings = SimpleNamespace(qualify_table_name=lambda name: f"D.S.{name}")
    service._session = Mock()
    service._session.sql.return_value.collect.return_value = [SimpleNamespace(as_dict=lambda: {
        "PROJECT_ID": "p", "PROJECT_NAME": "Migration", "STTM_ID": "m", "STTM_NAME": "Names",
        "DOMAIN": "Customer", "INTENDED_OUTCOME": "One legal name per customer",
    })]
    project = service._get_auto_map_project_context("p", "m")
    assert project.intended_outcome == "One legal name per customer"
    assert project.common_patterns == []
    service._session.sql.assert_called_once()
    assert service._session.sql.call_args.kwargs["params"] == ["m", "p"]
    with pytest.raises(ValueError, match="requested project"):
        service._get_auto_map_project_context("other", "m")


def test_focused_manifest_preserves_project_and_current_rule_without_promoting_guess():
    from app.core.automap_retrieval import AutoMapContext
    from tests.unit.core.test_automap_retrieval import payload
    value = payload(description_size=0)
    value["context"]["learning_context"].update({
        "automap_policy_version": POLICY_VERSION,
        "project_context": {"project_id": "allowed", "project_name": "Exact project",
                            "intended_outcome": "Preserve legal names", "common_patterns": [{"large": "unrelated history"}]},
    })
    value["context"]["workspace_context"] = {
        "snapshot_id": "saved", "mapping_intent": {"business_goal": "Current saved intent"},
        "mapping_rows": [{"target_column": "NAME0", "expression": "TRIM(a.X47)", "manually_saved": True},
                         {"target_column": "UNOWNED", "expression": "bad.NAME", "manually_saved": True}],
    }
    value["data"]["attributes"][0]["selected_mapping"] = {"expression": "LOWER(a.X47)", "accepted": False}
    context = AutoMapContext(value).manifest()
    assert context["context"]["project_context"]["intended_outcome"] == "Preserve legal names"
    assert "common_patterns" not in context["context"]["project_context"]
    assert context["context"]["snapshot_id"] == "saved"
    assert context["context"]["mapping_intent"]["business_goal"] == "Current saved intent"
    assert [row["target_column"] for row in context["context"]["current_mapping_rows"]] == ["NAME0"]
    assert context["data"]["attributes"][0]["selected_mapping"]["accepted"] is False
    assert "not independent historical proof" in context["context"]["current_mapping_policy"]