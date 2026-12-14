import copy

import pytest

from app.core.agent_payload_budget import AgentPayloadBudgetError, budget_agent_payload
from app.core.mapping_context import project_mapping_context


def test_packet_preserves_rules_graph_and_search_dependencies():
    table = {"database": "DB", "schema": "S", "table": "CONTACTS"}
    meaning = "Detailed critical rule. " * 80 + "Never replace NULL with zero."
    payload = {"data": {"attributes": [{"target_attribute": "DISPLAY_NAME"}]}, "context": {
        "target_table": {**table, "table": "HOUSEHOLD"}, "source_tables": [table],
        "semantic_context": [{"table": table, "semantic_model": {"attributes": [
            {"name": "OBSCURE", "summary": meaning}, {"name": "ID", "data_type": "NUMBER"},
            {"name": "UNRELATED", "summary": "Unrelated billing rate"},
        ]}}],
        "relation_graph": {"nodes": [{"relation_id": "contacts", "table": table, "alias": "c",
            "output_columns": [{"name": "OBSCURE"}, {"name": "ID"}, {"name": "UNRELATED"}]}],
            "edges": [{"edge_id": "one", "left_relation_id": "contacts", "right_relation_id": "contacts",
                       "join_type": "LEFT", "conditions": [{"left_column": "ID", "right_column": "ID"}]}],
            "filters": {"predicate": "c.ID > 0"}, "value_bindings": [{"value": "$FirmID", "resolved_value": "current"}]},
        "learning_context": {
            "source_candidates": {"DISPLAY_NAME": ["DB.S.CONTACTS.OBSCURE"]},
            "correction_history": [{"target_column": "DISPLAY_NAME", "correct_rule": meaning}],
            "mapping_precedents": [{"precedent_id": "p", "mappings": [
                {"target_column": "DISPLAY_NAME", "expression": "TRIM(c.OBSCURE)"},
                {"target_column": "OTHER", "expression": "c.UNRELATED"}]}],
        },
    }}
    original = copy.deepcopy(payload)
    result = project_mapping_context(payload)
    assert payload == original
    context = result["context"]
    assert context["relation_graph"] == payload["context"]["relation_graph"]
    columns = context["semantic_context"][0]["semantic_model"]["attributes"]
    assert {column["name"] for column in columns} == {"OBSCURE", "ID"}
    assert context["relation_graph"]["nodes"][0]["output_columns"][1]["name"] == "ID"
    assert next(column for column in columns if column["name"] == "OBSCURE")["summary"] == meaning
    assert context["learning_context"]["correction_history"][0]["correct_rule"] == meaning
    assert len(context["learning_context"]["mapping_precedents"][0]["mappings"]) == 1
    with pytest.raises(AgentPayloadBudgetError):
        budget_agent_payload(result, max_chars=100, max_bytes=100, enabled=False)


def test_ambiguous_unqualified_dependency_keeps_all_owners():
    tables = [{"database": "D", "schema": "S", "table": name} for name in ("ONE", "TWO")]
    result = project_mapping_context({"data": {"attributes": [{"target_attribute": "X"}]}, "context": {
        "semantic_context": [{"table": table, "semantic_model": {"attributes": [{"name": "MYSTERY", "summary": "Retain me"}]}} for table in tables],
        "learning_context": {"transformation_patterns": [{"target_column": "X", "expression": "COALESCE(MYSTERY, 0)"}]},
    }})
    assert all(item["semantic_model"]["attributes"][0]["name"] == "MYSTERY" for item in result["context"]["semantic_context"])


def test_unvalidated_historical_sql_is_not_authoritative_or_dependency_scope():
    result = project_mapping_context({"data": {"attributes": [{"target_attribute": "CITY"}]}, "context": {
        "learning_context": {"target_mapping_patterns": [
            {"pattern": {"pattern_id": "draft", "target_contract": {"target_column": "CITY"},
                         "validation_status": "extracted", "derived_dependencies": [{"sql_text": "SELECT bad("}]}},
            {"pattern": {"pattern_id": "published", "target_contract": {"target_column": "CITY"},
                         "validation_status": "published", "mapping_recipe": {"expression": "'City'"}}},
        ]},
    }})
    assert [item["pattern"]["pattern_id"] for item in result["context"]["learning_context"]["target_mapping_patterns"]] == ["published"]
    assert result["context"]["context_selection"]["broadening_applied"] is False


def test_parse_failure_in_historical_fragment_does_not_broaden_current_graph():
    result = project_mapping_context({"data": {"attributes": [{"target_attribute": "CITY"}]}, "context": {
        "learning_context": {"mapping_precedents": [{"mappings": [{"target_column": "CITY", "expression": "bad("}]}]},
    }})
    selection = result["context"]["context_selection"]
    assert selection["broadening_applied"] is False
    assert selection["unresolved_dependencies"][0].startswith("unparsed_precedent:")


def test_full_output_namespace_preserved_even_for_unselected_details():
    columns = [{"name": "CITY", "data_type": "TEXT"}, {"name": "OTHER", "data_type": "TEXT"}]
    result = project_mapping_context({"data": {"attributes": [{"target_attribute": "CITY"}]}, "context": {
        "relation_graph": {"nodes": [{"relation_id": "addresses", "kind": "PHYSICAL_TABLE", "output_columns": columns}]},
        "learning_context": {"source_candidates": {"CITY": ["addresses.CITY"]}},
    }})
    node = result["context"]["relation_graph"]["nodes"][0]
    assert [column["name"] for column in node["output_columns"]] == ["CITY", "OTHER"]
    assert node["output_column_default_type"] == "TEXT"
    assert "available_column_names" not in node


def test_selected_cte_meanings_survive_even_without_search_or_name_overlap():
    table = {"database": "DERIVED", "schema": "DERIVED", "table": "PREP"}
    columns = [{"name": f"FIELD_{index}", "business_meaning": f"Critical domain rule {index}", "null_behavior": "Do not replace missing values"} for index in range(260)]
    payload = {"data": {"attributes": [{"target_attribute": "CITY"}]}, "context": {
        "semantic_context": [{"table": table, "semantic_model": {"derived_source_id": "prep", "column_semantics": columns}}],
        "relation_graph": {"nodes": [{"relation_id": "prep", "kind": "DERIVED_SOURCE", "derived_source_id": "prep",
            "alias": "p", "sql_text": "SELECT * FROM DB.S.A", "output_columns": [{"name": item["name"]} for item in columns]}]},
        "learning_context": {"source_candidates": {"CITY": ["p.FIELD_0"]}},
    }}
    context = project_mapping_context(payload)["context"]
    sent = context["semantic_context"][0]["semantic_model"]["attributes"]
    assert len(sent) == 260
    assert next(item for item in sent if item["name"] == "FIELD_259")["business_meaning"] == "Critical domain rule 259"


def test_full_predicate_and_workspace_filter_meanings_are_mandatory():
    table = {"database": "D", "schema": "S", "table": "A"}
    payload = {"data": {"attributes": [{"target_attribute": "X"}]}, "context": {
        "semantic_context": [{"table": table, "semantic_model": {"attributes": [
            {"name": "ID", "business_meaning": "Stable key"}, {"name": "CODE", "business_meaning": "Canonical lookup code"},
            {"name": "PREFERRED", "business_meaning": "Primary address priority"} ]}}],
        "relation_graph": {"nodes": [{"relation_id": "a", "alias": "a", "table": table}],
            "edges": [{"left_relation_id": "a", "right_relation_id": "a", "additional_predicate": "a.CODE = 'US'"}]},
        "workspace_context": {"filters": {"filter_sql": "a.PREFERRED = TRUE"}},
        "learning_context": {"source_candidates": {"X": ["a.ID"]}},
    }}
    attributes = project_mapping_context(payload)["context"]["semantic_context"][0]["semantic_model"]["attributes"]
    assert {item["name"] for item in attributes} == {"ID", "CODE", "PREFERRED"}


def test_native_metric_keeps_transitive_logical_dependencies():
    import yaml
    from app.core.mapping_context import _project_native_view
    model = {"semantic_view": {"yaml": yaml.safe_dump({"tables": [{"name": "sales",
        "metrics": [{"name": "NET", "expr": "SUM(NET_AMOUNT)"}],
        "facts": [{"name": "NET_AMOUNT", "expr": "GROSS - DISCOUNT"}, {"name": "GROSS", "expr": "GROSS"},
                  {"name": "DISCOUNT", "expr": "DISCOUNT"}, {"name": "UNUSED", "expr": "UNUSED"}],
        "filters": [{"name": "ELIGIBLE", "expr": "STATUS = 'ACTIVE'"}],
        "dimensions": [{"name": "STATUS", "expr": "STATUS"}],
    }]})}}
    _project_native_view(model, {"NET"})
    table = model["semantic_view"]["definition"]["tables"][0]
    assert {item["name"] for item in table["facts"]} == {"NET_AMOUNT", "GROSS", "DISCOUNT"}
    assert table["dimensions"][0]["name"] == "STATUS"


def test_join_keys_alone_do_not_hide_nonlexical_source_meanings():
    tables = [{"database": "D", "schema": "S", "table": name} for name in ("A", "B")]
    payload = {"data": {"attributes": [{"target_attribute": "DISPLAY_NAME"}]}, "context": {
        "semantic_context": [{"table": table, "semantic_model": {"attributes": [
            {"name": "ID", "business_meaning": "Stable key"},
            {"name": "X47", "business_meaning": "Legal appellation", "null_behavior": "Unknown, not empty"},
        ]}} for table in tables],
        "relation_graph": {
            "nodes": [{"relation_id": name, "table": table} for name, table in zip(("a", "b"), tables)],
            "edges": [{"left_relation_id": "a", "right_relation_id": "b", "join_type": "LEFT",
                       "conditions": [{"left_column": "ID", "right_column": "ID"}]}],
        },
    }}
    context = project_mapping_context(payload)["context"]
    for item in context["semantic_context"]:
        attributes = {attribute["name"]: attribute for attribute in item["semantic_model"]["attributes"]}
        attribute = attributes["X47"]
        if "semantic_record_id" in attribute:
            attribute = context["column_semantic_records"][attribute["semantic_record_id"]]
        assert attribute["business_meaning"] == "Legal appellation"
        assert attribute["null_behavior"] == "Unknown, not empty"