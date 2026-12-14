from copy import deepcopy

import pytest
from sqlglot import parse_one

from app.core.automap_dependencies import dependency_projection


def test_only_proven_duplicate_expression_removed_sql_population_and_semantics_unchanged():
    value = {"sql_text": 'SELECT TRIM(a."Name") AS "Name", ROW_NUMBER() OVER (PARTITION BY a.ID ORDER BY a.DT DESC) AS RN '
                         'FROM D.S.A a LEFT JOIN D.S.B b ON a.ID = b.ID WHERE b.ACTIVE = TRUE QUALIFY RN = 1',
             "output_columns": [{"name": "Name", "expression": 'TRIM(a."Name")', "type": "TEXT", "null_behavior": "preserve"},
                                {"name": "RN", "expression": "wrong-expression", "grain": "one per ID"}],
             "grain_evidence": ["Reviewed deduplication"], "parent_relation_ids": ["a", "b"]}
    saved = deepcopy(value)
    result = dependency_projection(value)
    assert result["sql_text"] == value["sql_text"] and value == saved
    assert result["output_columns"][0] == {"name": "Name", "type": "TEXT", "null_behavior": "preserve"}
    assert result["output_columns"][1] == value["output_columns"][1]
    assert result["grain_evidence"] == value["grain_evidence"] and result["parent_relation_ids"] == ["a", "b"]


def test_unknown_or_ambiguous_dependency_remains_exact():
    for sql in ("SELECT ??? FROM (", "SELECT X AS N, Y AS N FROM A"):
        value = {"sql_text": sql, "output_columns": [{"name": "N", "expression": "X"}]}
        assert dependency_projection(value) == value


def test_passthrough_wrapper_removes_only_unreachable_ctes_and_duplicate_catalog_expression():
    value = {"sql_text": 'WITH unrelated AS (SELECT 99 AS ID), base AS (SELECT ID FROM D.S.A), '
             'final AS (SELECT TRIM(a."Name") AS "Name", a.ID FROM D.S.A a '
             'LEFT JOIN base b ON a.ID=b.ID WHERE b.ID > 0 QUALIFY ROW_NUMBER() OVER (ORDER BY a.ID)=1) '
             'SELECT * FROM final',
             "output_columns": [{"name": "Name", "expression": 'TRIM(a."Name")', "null_behavior": "preserve"}]}
    result = dependency_projection(value)
    assert result["dependency_projection"]["removed_unreachable_ctes"] == ["unrelated"]
    assert 'base AS' in result["sql_text"] and 'LEFT JOIN base' in result["sql_text"]
    assert 'WHERE b.ID > 0' in result["sql_text"] and 'QUALIFY ROW_NUMBER()' in result["sql_text"]
    assert result["output_columns"] == [{"name": "Name", "null_behavior": "preserve"}]
    original = parse_one(value["sql_text"], read="snowflake")
    original.args["with_"].set("expressions", original.args["with_"].expressions[1:])
    assert parse_one(result["sql_text"], read="snowflake") == original


@pytest.mark.parametrize("sql, removed", [
    ("WITH outer_unused AS (SELECT 1 ID), base AS (SELECT 2 ID) SELECT ID FROM base WHERE EXISTS (SELECT 1 FROM outer_unused)", []),
    ("WITH base AS (SELECT 1 ID) SELECT * FROM (WITH base AS (SELECT 2 ID) SELECT * FROM base)", ["base"]),
    ("WITH base AS (SELECT 1 ID), unused AS (SELECT 2 ID) SELECT ID FROM base UNION ALL SELECT ID FROM unused", []),
    ("WITH unused AS (SELECT 1 ID) SELECT ID FROM D.S.unused", ["unused"]),
    ('WITH "Case" AS (SELECT 1 ID), "case" AS (SELECT 2 ID) SELECT * FROM "Case"', ["case"]),
    ("WITH RECURSIVE unused AS (SELECT 1 ID), base AS (SELECT 2 ID) SELECT * FROM base", []),
])
def test_cte_reachability_preserves_subqueries_shadowing_union_and_recursive_scope(sql, removed):
    result = dependency_projection({"sql_text": sql})
    assert result.get("dependency_projection", {}).get("removed_unreachable_ctes", []) == removed
    if not removed:
        assert result["sql_text"] == sql


def test_unrelated_catalog_lineage_deferred_only_when_required_outputs_are_proven():
    value = {"sql_text": 'SELECT ID AS ID, TRIM("Name") AS "Name" FROM D.S.A',
             "output_columns": [{"name": "ID", "source_references": ["A.ID"]},
                {"name": "Name", "source_references": ['A."Name"'], "null_behavior": "preserve", "data_type": "VARCHAR"}]}
    result = dependency_projection(value, required_outputs={"ID"})
    assert result["sql_text"] == value["sql_text"]
    assert result["output_columns"][0] == value["output_columns"][0]
    assert result["output_columns"][1] == {"name": "Name", "null_behavior": "preserve", "data_type": "VARCHAR"}
    assert dependency_projection(value, required_outputs={"UNKNOWN"}) == value


def test_ambiguous_star_join_does_not_defer_output_catalog():
    value = {"sql_text": "WITH base AS (SELECT ID FROM D.S.A) SELECT * FROM base a JOIN base b ON a.ID=b.ID",
             "output_columns": [{"name": "ID", "expression": "ID", "source_references": ["A.ID"]}]}
    assert dependency_projection(value, required_outputs={"ID"}) == value