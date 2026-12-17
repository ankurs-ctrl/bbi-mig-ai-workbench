"""Offline structural checks of the integrated snapshot, parser and compiler."""
import json
from urllib.parse import quote

import pytest
from sqlglot import exp, parse_one

from app.core.mapping_sql import MappingSqlService
from app.core.sql_parser import parse_sql_document
from app.core.workspace_snapshot import canonical_derived_source, relation_graph, base_query_sql
from app.schema.mapping_sql import MappingSqlCompileRequest, MappingSqlParseRequest
from app.schema.workspace_context import WorkspaceDerivedSourceRef


SQL = '''WITH "Users" AS (SELECT ID AS "User ID" FROM DB.SRC.USERS)
SELECT a."User ID" AS OWNER_ID, "Created By"."User ID" AS CREATOR_ID
FROM "Users" a LEFT JOIN "Users" "Created By" ON a."User ID" = "Created By"."User ID"'''


def sources():
    parsed = parse_sql_document(SQL).to_dict()
    cte = parsed['ctes'][0]
    definition_id = 'sql-cte:upload:Users'
    return [canonical_derived_source(WorkspaceDerivedSourceRef.model_validate(item)) for item in [
        dict(id=definition_id, name='Users', is_selected=False, sql_text=cte['sql_text'],
             definition_sql=cte['definition_sql'], query_scope=cte['scope_contract'],
             output_columns=[{'name': 'User ID', 'sql_name': '"User ID"', 'data_type': 'NUMBER'}]),
        *(dict(id=f'sql-cte-instance:{quote(definition_id, safe="")}:{quote(alias, safe="")}',
               name=alias, is_selected=True, definition_source_id=definition_id)
          for alias in ['a', '"Created By"']),
    ]]


def graph_and_sources():
    records = sources()
    graph = relation_graph(source_tables=[], derived_sources=records, derived_edges=[{
        'left_relation_id': records[1]['id'], 'right_relation_id': records[2]['id'], 'join_type': 'LEFT',
        'conditions': [{'left_column': '"User ID"', 'right_column': '"User ID"'}],
    }])
    return graph, records


def test_shared_definition_snapshot_compile_and_structural_reparse():
    graph, records = graph_and_sources()
    reopened = json.loads(json.dumps(records))
    assert [canonical_derived_source(WorkspaceDerivedSourceRef.model_validate(item)) for item in reopened] == records
    assert records[0]['output_columns'][0]['sql_name'] == '"User ID"'
    step_one = parse_one(base_query_sql(graph, records[1]['id']), read='snowflake')
    assert len(step_one.args['with_'].expressions) == 1
    assert step_one.args['from_'].this.alias == 'a'
    assert step_one.args['joins'][0].this.args['alias'].this.args['quoted']
    service = MappingSqlService(session=None, analyst_client=None)
    result = service.compile(MappingSqlCompileRequest.model_validate({
        'relation_graph': graph, 'driving_relation_id': records[1]['id'], 'validate_with_explain': False,
        'mappings': [{'target_column': 'OWNER_ID', 'source_columns': ['a."User ID"']},
                     {'target_column': 'CREATOR_ID', 'source_columns': ['"Created By"."User ID"']}],
    }))
    query = parse_one(result.preview_sql, read='snowflake')
    assert len(query.args['with_'].expressions) == 1
    assert query.args['from_'].this.name == 'Users'
    assert query.args['joins'][0].this.alias == 'Created By'
    assert query.args['joins'][0].this.args['alias'].this.args['quoted']
    assert len([table for table in query.find_all(exp.Table) if table.catalog == 'DB']) == 1
    descriptors = [graph['nodes'][0]]
    parsed = service.parse(MappingSqlParseRequest(sql=result.preview_sql, current_workspace={'derived_sources': descriptors}))
    assert parsed.parsed_workspace['parsed_document']['ctes'][0]['existing_relation_id'] == records[0]['id']


@pytest.mark.parametrize('surface', ['source', 'mapping'])
@pytest.mark.parametrize('changed', [False, True])
def test_both_parser_surfaces_match_full_quoted_definition_only(surface, changed):
    graph, records = graph_and_sources()
    descriptor = graph['nodes'][0]
    sql = SQL.replace('FROM DB.SRC.USERS', 'FROM DB.SRC.USERS WHERE ID > 0') if changed else SQL
    if surface == 'source':
        import app.api  # load router package in its supported order
        from app.routers.derived_source import parse_derived_source
        from app.schema.derived_source import DerivedSourceParseRequest
        document = parse_derived_source(DerivedSourceParseRequest(sql=sql, existing_derived_sources=[descriptor]))
    else:
        document = MappingSqlService(session=None, analyst_client=None).parse(MappingSqlParseRequest(
            sql=sql, current_workspace={'derived_sources': [descriptor]},
        )).parsed_workspace['parsed_document']
    assert document['ctes'][0].get('existing_relation_id') == (None if changed else records[0]['id'])


@pytest.mark.parametrize('damage', ['missing', 'chain', 'own_sql', 'cycle'])
def test_invalid_shared_bindings_fail_before_snapshot_graph_return(damage):
    records = sources()
    if damage == 'missing':
        records = records[1:]
    elif damage == 'chain':
        records[0]['definition_source_id'] = records[1]['id']
    elif damage == 'own_sql':
        records[1]['sql_text'] = 'SELECT 1'
    else:
        records[0]['parent_derived_source_ids'] = [records[0]['id']]
    with pytest.raises(ValueError):
        relation_graph(source_tables=[], derived_sources=records)


@pytest.mark.parametrize('damage', ['missing', 'chain', 'own_sql'])
def test_invalid_graph_is_rejected_by_renderer_and_compiler(damage):
    graph, records = graph_and_sources()
    if damage == 'missing':
        graph['nodes'] = graph['nodes'][1:]
    elif damage == 'chain':
        graph['nodes'][0]['definition_relation_id'] = records[1]['id']
    else:
        graph['nodes'][1]['sql_text'] = 'SELECT 1'
    with pytest.raises(ValueError, match='[Ii]nvalid shared'):
        base_query_sql(graph, records[1]['id'])
    with pytest.raises(ValueError, match='invalid shared'):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest.model_validate({
            'relation_graph': graph, 'driving_relation_id': records[1]['id'], 'validate_with_explain': False,
            'mappings': [{'target_column': 'OWNER_ID', 'source_columns': ['a."User ID"']}],
        }))


def test_dependency_order_is_structural_and_unselected_library_is_not_an_outer_source():
    parent = canonical_derived_source(dict(id='sql-cte:p:Parent', name='Parent', is_selected=False, sql_text='SELECT 1 AS ID'))
    child = canonical_derived_source(dict(id='sql-cte:p:Child', name='Child', is_selected=True,
        sql_text='SELECT ID FROM cte_parent', parent_derived_source_ids=[parent['id']]))
    unused = canonical_derived_source(dict(id='unused', name='unused', is_selected=False, sql_text='SELECT 99'))
    graph = relation_graph(source_tables=[], derived_sources=[child, unused, parent])
    assert {node['relation_id'] for node in graph['nodes']} == {parent['id'], child['id']}
    query = parse_one(base_query_sql(graph, None), read='snowflake')
    assert [cte.alias for cte in query.args['with_'].expressions] == ['cte_parent', 'cte_child']
    assert query.args['from_'].this.name == 'cte_child'


@pytest.mark.parametrize('aliases', [('a', 'A'), ('a', '"A"'), ('"a"', '"a"')])
def test_real_outer_alias_collisions_remain_rejected(aliases):
    graph, records = graph_and_sources()
    for node, alias in zip(graph['nodes'][1:], aliases):
        node['alias'] = alias
    with pytest.raises(ValueError, match='Duplicate relation alias'):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest.model_validate({
            'relation_graph': graph, 'driving_relation_id': records[1]['id'], 'validate_with_explain': False,
            'mappings': [{'target_column': 'ID', 'source_columns': [f'{aliases[0]}."User ID"']}],
        }))


def test_duplicate_opaque_ids_remain_rejected():
    graph, records = graph_and_sources()
    graph['nodes'].append(dict(graph['nodes'][1]))
    with pytest.raises(ValueError, match='Relation IDs must be unique'):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest.model_validate({
            'relation_graph': graph, 'validate_with_explain': False,
            'mappings': [{'target_column': 'ID', 'source_columns': ['a."User ID"']}],
        }))


def test_duplicate_definition_names_remain_rejected_in_with_namespace():
    graph, records = graph_and_sources()
    graph['nodes'].append({**graph['nodes'][0], 'relation_id': 'different-definition'})
    with pytest.raises(ValueError, match='Duplicate CTE definition alias'):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest.model_validate({
            'relation_graph': graph, 'validate_with_explain': False,
            'mappings': [{'target_column': 'ID', 'source_columns': ['a."User ID"']}],
        }))


@pytest.mark.parametrize('location', ['driver', 'edge', 'dependency'])
def test_opaque_occurrence_ids_do_not_accept_case_folded_misspellings(location):
    graph, records = graph_and_sources()
    request = {'relation_graph': graph, 'driving_relation_id': records[1]['id'], 'validate_with_explain': False,
               'mappings': [{'target_column': 'ID', 'source_columns': ['a."User ID"']}]}
    if location == 'driver':
        request['driving_relation_id'] = records[1]['id'].upper()
    elif location == 'edge':
        graph['edges'][0]['left_relation_id'] = records[1]['id'].upper()
    else:
        request['mappings'][0]['source_dependencies'] = [records[1]['id'].upper() + '.ID']
    with pytest.raises(ValueError, match='[Uu]ndefined relation|Driving relation does not exist'):
        MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest.model_validate(request))
