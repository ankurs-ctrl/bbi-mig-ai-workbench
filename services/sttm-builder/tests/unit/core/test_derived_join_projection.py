from copy import deepcopy

import pytest
from app.core.derived_join_projection import passthrough, project_derived_relationships
from app.schema.table_selection import DerivedRelationshipSource, RelationshipItem


def relationship():
    return RelationshipItem(id="physical", left_table={"database": "D", "schema": "S", "table": "A"},
        right_table={"database": "D", "schema": "S", "table": "B"}, join_type="LEFT", confidence=0.99,
        conditions=[{"left_column": "ID", "right_column": "A_ID"}, {"left_column": "TENANT", "right_column": "TENANT"}])


def test_compound_join_projects_exact_aliases_without_mutating_graph():
    join = relationship()
    original = deepcopy(join)
    derived = DerivedRelationshipSource(id="derived_1", sql="SELECT a.ID AS KEY, a.TENANT FROM D.S.A a WHERE a.ACTIVE=TRUE")
    results = project_derived_relationships([join], [derived])
    assert len(results) == 1
    result = results[0]
    assert result.left_relation_id == "derived_1"
    assert [item.left_column for item in result.conditions] == ["KEY", "TENANT"]
    assert result.join_type == "LEFT" and result.review_required and not result.locked
    assert result.evidence["physical_relationship_id"] == "physical"
    assert join == original


@pytest.mark.parametrize("sql", [
    "SELECT * FROM D.S.A", "SELECT ID, COUNT(*) FROM D.S.A GROUP BY ID",
    "SELECT DISTINCT ID FROM D.S.A", "SELECT ID+1 AS ID FROM D.S.A",
    "SELECT a.ID FROM D.S.A a JOIN D.S.B b ON a.ID=b.ID", "SELECT ID FROM A",
    "SELECT ID AS X, TENANT AS X FROM D.S.A", "SELECT ID FROM D.S.A LIMIT 1",
    'SELECT "x".ID FROM D.S.A "X"', "SELECT ID FROM D.S.A; DELETE FROM D.S.A",
])
def test_ambiguous_computed_or_population_changing_shape_is_not_projected(sql):
    assert passthrough(sql) is None


def test_missing_compound_key_or_wrong_database_cannot_create_partial_join():
    assert project_derived_relationships([relationship()], [DerivedRelationshipSource(id="d", sql="SELECT ID FROM D.S.A")]) == []
    assert project_derived_relationships([relationship()], [DerivedRelationshipSource(id="d", sql="SELECT ID,TENANT FROM OTHER.S.A")]) == []


def test_nullable_side_filter_is_not_projected():
    join = relationship()
    derived = DerivedRelationshipSource(id="d", sql="SELECT A_ID,TENANT FROM D.S.B WHERE ACTIVE=TRUE")
    assert project_derived_relationships([join], [derived]) == []
