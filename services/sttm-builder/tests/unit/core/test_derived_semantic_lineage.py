from app.core.derived_semantic_lineage import inherit_derived_semantics
from app.schema.common import TableRef
from app.schema.derived_source import DerivedSourceRecord


def record(sql, **values):
    return DerivedSourceRecord(derived_source_id="cte", derived_source_name="prep", sql_text=sql,
        source_tables=[TableRef(database="DB", schema="S", table="A")], **values)


PHYSICAL = [{"database": "DB", "schema_name": "S", "table_name": "A", "semantic_model": {
    "attributes": [
        {"name": "ID", "data_type": "NUMBER", "business_meaning": "Legacy household key", "semantic_role": "identifier"},
        {"name": "NAME", "data_type": "VARCHAR", "business_meaning": "Household display name", "max_length": 100},
    ],
}}]


def test_nested_stars_inherit_passthrough_meanings_and_lineage():
    source = record("WITH first AS (SELECT * FROM DB.S.A), prep AS (SELECT ID AS KEY, NAME FROM first) SELECT * FROM prep")
    result = inherit_derived_semantics([source], PHYSICAL)[0]
    assert [item["name"] for item in result.output_columns] == ["KEY", "NAME"]
    assert result.column_semantics[0]["business_meaning"] == "Legacy household key"
    assert result.column_semantics[0]["source_columns"] == ["DB.S.A.ID"]
    assert result.column_semantics[0]["business_meaning_status"] == "inherited"
    assert result.column_semantics[1]["max_length"] == 100


def test_transformed_outputs_keep_expression_but_do_not_invent_meaning():
    source = record("SELECT UPPER(NAME) AS CLEAN FROM DB.S.A")
    result = inherit_derived_semantics([source], PHYSICAL)[0]
    assert result.column_semantics[0]["expression"] == "UPPER(NAME)"
    assert result.column_semantics[0]["business_meaning_status"] == "unknown"
    assert not result.column_semantics[0].get("business_meaning")
    assert result.column_semantics[0]["source_columns"] == ["DB.S.A.NAME"]


def test_declared_meanings_win_and_generated_fallbacks_do_not():
    source = record("SELECT ID, UPPER(NAME) AS CLEAN FROM DB.S.A", column_semantics=[
        {"name": "ID", "business_meaning": "Id", "business_meaning_status": "fallback"},
        {"name": "CLEAN", "business_meaning": "Uppercase household label", "business_meaning_status": "declared"},
    ])
    result = inherit_derived_semantics([source], PHYSICAL)[0]
    assert result.column_semantics[0]["business_meaning"] == "Legacy household key"
    assert result.column_semantics[1]["business_meaning"] == "Uppercase household label"
    assert source.column_semantics[0]["business_meaning"] == "Id"


def test_declared_cte_output_aliases_propagate():
    result = inherit_derived_semantics([record("WITH prep(KEY,LABEL) AS (SELECT ID, NAME FROM DB.S.A) SELECT * FROM prep")], PHYSICAL)[0]
    assert [item["name"] for item in result.output_columns] == ["KEY", "LABEL"]


def test_ambiguous_unqualified_column_does_not_claim_meaning():
    result = inherit_derived_semantics([record("SELECT ID FROM DB.S.A a JOIN DB.S.A b ON a.ID=b.ID")], PHYSICAL)[0]
    assert result.column_semantics[0]["business_meaning_status"] == "unknown"


def test_set_operation_does_not_assume_branches_have_same_semantics():
    result = inherit_derived_semantics([record("SELECT ID FROM DB.S.A UNION ALL SELECT NAME FROM DB.S.A")], PHYSICAL)[0]
    assert result.output_columns == []
    assert result.semantic_projection["lineage_diagnostics"]


def test_verified_passthrough_with_declared_grain_completes_semantic_contract():
    source = record("SELECT ID, NAME FROM DB.S.A", purpose="Prepare households",
        business_description="Household pass-through", grain="One row per household", keys=["ID"])
    result = inherit_derived_semantics([source], PHYSICAL)[0]
    assert result.semantic_quality == "complete"
    assert result.semantic_projection["semantic_coverage_issues"] == []