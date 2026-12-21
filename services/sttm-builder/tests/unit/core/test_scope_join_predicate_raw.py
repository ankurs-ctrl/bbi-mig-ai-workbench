"""Authored JOIN predicates keep their `$variable` text next to the inlined one."""
from app.core.sql_parser import parse_sql_document

SQL = """SET Prefix = 'ACME_';
SELECT a.ID AS KEY_ID
FROM D.S.A a
LEFT JOIN D.S.B b ON $Prefix || a.ID = b.LEGACY_ID
LEFT JOIN D.S.C c ON a.ID = c.ID
"""


def outer_joins(parsed):
    scope = next(item for item in parsed["query_scopes"] if not item.get("parent_scope_id"))
    return scope["joins"]


def test_inlined_predicate_keeps_authored_variable_text():
    joins = outer_joins(parse_sql_document(SQL).to_dict())
    assert "'ACME_'" in joins[0]["predicate"] and "$Prefix" not in joins[0]["predicate"]
    assert joins[0]["predicate_raw"].startswith("$Prefix ||")


def test_predicate_without_variables_has_no_raw_copy():
    joins = outer_joins(parse_sql_document(SQL).to_dict())
    assert "predicate_raw" not in joins[1]


def test_compiler_keeps_variable_in_join_and_resolves_it_for_preview():
    from app.core.mapping_sql import MappingSqlService
    from app.schema.common import TableRef
    from app.schema.mapping_sql import MappingSqlCompileRequest, MappingSqlMappingItem
    from app.schema.sttm_builder import RelationEdge, RelationGraphContext, RelationNode, RelationNodeKind, ValueBinding

    graph = RelationGraphContext(
        nodes=[RelationNode(relation_id=name, alias=name, kind=RelationNodeKind.PHYSICAL_TABLE,
                            table=TableRef(database="DB", schema="SRC", table=name.upper())) for name in ("a", "b")],
        edges=[RelationEdge(edge_id="e", left_relation_id="a", right_relation_id="b", join_type="LEFT",
                            additional_predicate="$Prefix || a.ID = b.LEGACY_ID")],
        value_bindings=[ValueBinding(binding_id="prefix", value="$Prefix", resolved_value="ACME_", data_type="VARCHAR",
                                     is_placeholder=True, resolution_status="project_attribute")])
    response = MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest(
        relation_graph=graph, driving_relation_id="a", validate_with_explain=False,
        mappings=[MappingSqlMappingItem(target_column="FLAG", mapping_mode="constant", constant_value="Yes")]))
    assert "$Prefix || a.ID = b.LEGACY_ID" in response.canonical_preview_sql
    assert "'ACME_' || a.ID = b.LEGACY_ID" in response.preview_sql
