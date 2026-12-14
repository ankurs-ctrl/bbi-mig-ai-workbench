import pytest

from app.core.sttm_builder import STTMBuilderService, _normalize_source_mappings
from app.core.mapping_sql import MappingSqlService
from app.schema.mapping_sql import MappingSqlCompileRequest, MappingSqlMappingItem
from app.schema.sttm_builder import AttributeMapping, RelationGraphContext, RelationNode, SubAgent


@pytest.mark.parametrize("value, expected", [(False, "FALSE"), (True, "TRUE"), (0, "0"), (2.5, "2.5"), (None, None), ("false", "false"), ("", "")])
@pytest.mark.parametrize("shape", ["object", "list"])
def test_agent_constants_preserve_false_zero_null_and_strings(value, expected, shape):
    row = {"source_attributes": [], "confidence_score": 0.9,
           "mapping_mode": "constant", "constant_value": value, "value": "wrong fallback"}
    mappings = {"FLAG": row} if shape == "object" else [{"target": "FLAG", **row}]
    result = STTMBuilderService._validate_result(SubAgent.SOURCE_MAPPING_AGENT, {"mappings": mappings})
    assert result.mappings["FLAG"].constant_value == expected


@pytest.mark.parametrize("shape", ["object", "list"])
def test_invalid_target_does_not_discard_valid_batch_members(shape):
    rows = {"FLAG": {"source_attributes": [], "confidence_score": 0.9,
                     "mapping_mode": "constant", "constant_value": {"bad": "object"}},
            "NAME": {"source_attributes": ["src.NAME"], "confidence_score": 0.9}}
    raw = rows if shape == "object" else [{"target": target, **row} for target, row in rows.items()]
    result = _normalize_source_mappings({"mappings": raw})
    assert result["NAME"].source_attributes == ["src.NAME"]
    assert result["FLAG"].transformation_classification == "unresolved"
    assert result["FLAG"].source_attributes == []
    assert "constant_value" in result["FLAG"].unmatched_reason


def _derived_graph():
    return RelationGraphContext(nodes=[RelationNode(
        relation_id="sql-cte:derived_source_agreements_fgbus3", kind="DERIVED_SOURCE",
        derived_source_id="sql-cte:derived_source_agreements_fgbus3",
        alias="cte_derived_source_agreements_fgbus3",
        sql_text='SELECT CAST(NULL AS DATE) AS "SignedDate" WHERE 1 = 1',
        output_columns=[{"name": "SignedDate", "data_type": "DATE"}],
    )])


def test_actual_7401_derived_identity_binds_quoted_column_to_canonical_relation():
    graph = _derived_graph()
    response = MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest(
        relation_graph=graph, validate_with_explain=False,
        mappings=[MappingSqlMappingItem(target_column="SIGNED_DATE__C",
            source_columns=['derived_source_agreements_fgbus3."SignedDate"'], rule="Direct")],
    ))
    assert response.ready
    assert 'cte_derived_source_agreements_fgbus3."SignedDate" AS SIGNED_DATE__C' in response.canonical_preview_sql
    assert response.required_relation_ids == [graph.nodes[0].relation_id]
    assert "WHERE 1 = 1" in response.preview_sql


def test_derived_alias_rewrite_does_not_modify_string_literals():
    graph = _derived_graph()
    nodes = {node.relation_id: node for node in graph.nodes}
    aliases = {node.relation_id: node.alias for node in graph.nodes}
    result = MappingSqlService._normalize_legacy_expression_aliases(
        "COALESCE(derived_source_agreements_fgbus3.\"SignedDate\", 'derived_source_agreements_fgbus3.SignedDate')",
        nodes, {node.alias.upper(): node.relation_id for node in graph.nodes}, aliases)
    assert 'cte_derived_source_agreements_fgbus3."SignedDate"' in result
    assert "'derived_source_agreements_fgbus3.SignedDate'" in result


@pytest.mark.parametrize("source", ['unknown_agreements."SignedDate"', 'derived_source_agreements_fgbus3."signeddate"'])
def test_unknown_derived_alias_or_wrong_quoted_case_is_rejected(source):
    with pytest.raises(ValueError):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest(
            relation_graph=_derived_graph(), validate_with_explain=False,
            mappings=[MappingSqlMappingItem(target_column="SIGNED_DATE__C", source_columns=[source], rule="Direct")]))


def test_ambiguous_derived_identity_is_not_guessed():
    graph = _derived_graph()
    graph.nodes.append(graph.nodes[0].model_copy(update={
        "relation_id": "other", "alias": "cte_other", "derived_source_id": graph.nodes[0].derived_source_id}))
    with pytest.raises(ValueError, match="Undefined relation or alias"):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest(
            relation_graph=graph, validate_with_explain=False,
            mappings=[MappingSqlMappingItem(target_column="SIGNED_DATE__C",
                source_columns=['derived_source_agreements_fgbus3."SignedDate"'], rule="Direct")]))


def test_normalized_boolean_compiles_as_boolean_not_null_or_string():
    mapping = _normalize_source_mappings({"FLAG": {
        "source_attributes": [], "confidence_score": 1,
        "mapping_mode": "constant", "constant_value": False}})["FLAG"]
    assert MappingSqlService._compile_constant(mapping.constant_value, "BOOLEAN") == "FALSE"


@pytest.mark.parametrize("value", [{"x": 1}, [False], float("nan"), float("inf")])
def test_non_scalar_or_nonfinite_constants_remain_invalid(value):
    with pytest.raises(ValueError):
        AttributeMapping(source_attributes=[], confidence_score=1, constant_value=value)


def test_15_target_batch_keeps_other_targets_when_one_record_is_invalid():
    rows = {f"TARGET_{index}": {"source_attributes": ["src.ID"], "confidence_score": 0.9}
            for index in range(15)}
    rows["TARGET_7"]["constant_value"] = [False]
    result = STTMBuilderService._validate_result(SubAgent.SOURCE_MAPPING_AGENT, {"mappings": rows})
    assert len(result.mappings) == 15
    assert sum(row.transformation_classification == "unresolved" for row in result.mappings.values()) == 1
    assert result.mappings["TARGET_7"].constant_value is None


@pytest.mark.parametrize("value, expected", [(False, "FALSE"), (0, "0")])
def test_legacy_list_value_field_is_normalized_when_constant_value_is_absent(value, expected):
    result = _normalize_source_mappings({"mappings": [{"target": "FLAG", "sources": [],
        "mapping_mode": "constant", "value": value}]})
    assert result["FLAG"].constant_value == expected


def test_quoted_column_expression_alone_adds_derived_relation_dependency():
    graph = _derived_graph()
    assert MappingSqlService._expression_relation_ids(
        'COALESCE(cte_derived_source_agreements_fgbus3."SignedDate", NULL)',
        {graph.nodes[0].alias.upper(): graph.nodes[0].relation_id}) == {graph.nodes[0].relation_id}


def test_alias_repair_does_not_invent_join_to_disconnected_physical_driving_relation():
    from app.schema.common import TableRef

    graph = _derived_graph()
    graph.nodes.insert(0, RelationNode(relation_id="DB.SRC.MASTER", alias="master",
        kind="PHYSICAL_TABLE", table=TableRef(database="DB", schema="SRC", table="MASTER")))
    with pytest.raises(ValueError, match="disconnected from the driving relation"):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest(
            relation_graph=graph, driving_relation_id="DB.SRC.MASTER", validate_with_explain=False,
            mappings=[MappingSqlMappingItem(target_column="SIGNED_DATE__C",
                source_columns=['derived_source_agreements_fgbus3."SignedDate"'], rule="Direct")]))