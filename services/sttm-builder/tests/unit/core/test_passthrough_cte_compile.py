"""Uploaded `SELECT * FROM <master table>` CTEs compile like the table they wrap.

Kovitz-shaped scripts declare lookup CTEs such as
``USER_MASTER AS (SELECT * FROM IDENTIFIER($UserMasterTable))``. The upload keeps
each one as a derived source with no declared output columns, joined to the
driver, while the master table itself is also selected but never joined.
"""
import pytest

from app.core.mapping_sql import MappingSqlService
from app.schema.common import TableRef
from app.schema.mapping_sql import MappingSqlCompileRequest, MappingSqlMappingItem
from app.schema.sttm_builder import (
    RelationEdge, RelationGraphContext, RelationNode, RelationNodeKind, RelationshipConditionItem,
)

MASTER = 'D.M.MAPPER_USER'
SOURCE = 'sql-cte:upload:statement:1/scope:3:SOURCE'
USER_MASTER = 'sql-cte:upload:statement:1/scope:0:USER_MASTER'
ENVELOPE = f'WITH USER_MASTER AS (SELECT * FROM {MASTER}) SELECT * FROM USER_MASTER'


def master_node(relation_id=MASTER, alias='mapper_user_b2yi65'):
    return RelationNode(relation_id=relation_id, alias=alias, kind=RelationNodeKind.PHYSICAL_TABLE,
                        table=TableRef(database='D', schema='M', table='MAPPER_USER'))


def passthrough(relation_id=USER_MASTER, alias='cte_user_master', sql=ENVELOPE):
    return RelationNode(relation_id=relation_id, alias=alias, kind=RelationNodeKind.DERIVED_SOURCE,
                        derived_source_id=relation_id, sql_text=sql, base_relation_ids=[MASTER])


def graph(*extra_nodes, edges=None, user_master=None):
    source = RelationNode(
        relation_id=SOURCE, alias='cte_source', kind=RelationNodeKind.DERIVED_SOURCE, derived_source_id=SOURCE,
        sql_text='SELECT a.ID AS LegacyCRMID, a.OWNERID AS Owner FROM D.K.ACCOUNTS a',
        output_columns=[{'name': 'LegacyCRMID'}, {'name': 'Owner'}], base_relation_ids=['D.K.ACCOUNTS'])
    user_master = user_master or passthrough()
    return RelationGraphContext(
        nodes=[source, master_node(), user_master, *extra_nodes],
        edges=edges if edges is not None else [RelationEdge(
            edge_id='owner', left_relation_id=SOURCE, right_relation_id=user_master.relation_id, join_type='LEFT',
            conditions=[RelationshipConditionItem(left_column='Owner', operator='=', right_column='SOURCE_CRM_ID')])])


def compile_rows(relation_graph, *sources):
    return MappingSqlService(session=None, analyst_client=None).compile(MappingSqlCompileRequest(
        relation_graph=relation_graph, driving_relation_id=SOURCE, validate_with_explain=False,
        mappings=[MappingSqlMappingItem(target_column='LEGACY_ID__C', mapping_mode='source',
                                        source_columns=['cte_source.LegacyCRMID'])]
        + [MappingSqlMappingItem(target_column=f'OWNER_{index}', mapping_mode='source', source_columns=[source])
           for index, source in enumerate(sources)]))


def test_passthrough_cte_without_declared_columns_compiles():
    # Before: "Derived relation ...USER_MASTER has no validated output-column contract."
    compiled = compile_rows(graph(), 'cte_user_master.TARGET_CRM_ID')
    assert 'cte_user_master.TARGET_CRM_ID AS OWNER_0' in compiled.canonical_preview_sql
    assert 'LEFT JOIN cte_user_master' in compiled.canonical_preview_sql


def test_passthrough_contract_uses_master_table_columns_when_known():
    known = graph()
    known.nodes[1].output_columns = [{'name': 'SOURCE_CRM_ID'}, {'name': 'TARGET_CRM_ID'}]
    assert compile_rows(known, 'cte_user_master.TARGET_CRM_ID')
    with pytest.raises(ValueError, match='Column MISSING_COLUMN is not produced'):
        compile_rows(known, 'cte_user_master.MISSING_COLUMN')


def test_unjoined_master_table_rebinds_to_its_joined_passthrough():
    # Before: "Required relations are disconnected from the driving relation: D.M.MAPPER_USER ..."
    compiled = compile_rows(graph(), 'mapper_user_b2yi65.TARGET_CRM_ID', 'D.M.MAPPER_USER.SOURCE_CRM_ID')
    sql = compiled.canonical_preview_sql
    assert 'cte_user_master.TARGET_CRM_ID AS OWNER_0' in sql
    assert 'cte_user_master.SOURCE_CRM_ID AS OWNER_1' in sql
    assert 'MAPPER_USER AS' not in sql
    assert any('cte_user_master' in warning and 'OWNER_0' in warning for warning in compiled.warnings)


@pytest.mark.parametrize('sql', [
    f'SELECT * FROM {MASTER} WHERE TARGET_CRM_ID IS NOT NULL',
    f'SELECT DISTINCT * FROM {MASTER}',
    f'SELECT u.* FROM {MASTER} u JOIN D.M.OTHER o ON u.ID = o.ID',
    f'SELECT *, 1 AS FLAG FROM {MASTER}',
])
def test_shaped_cte_is_not_treated_as_a_passthrough(sql):
    shaped = graph(user_master=passthrough(sql=sql))
    with pytest.raises(ValueError, match='disconnected'):
        compile_rows(shaped, 'mapper_user_b2yi65.TARGET_CRM_ID')


def test_two_joined_passthroughs_of_one_master_table_stay_ambiguous():
    second = passthrough(relation_id='sql-cte:upload:statement:1/scope:1:CREATE_USER', alias='cte_create_user')
    edges = [RelationEdge(edge_id=name, left_relation_id=SOURCE, right_relation_id=relation_id, join_type='LEFT',
                          conditions=[RelationshipConditionItem(left_column='Owner', operator='=', right_column='SOURCE_CRM_ID')])
             for name, relation_id in (('owner', USER_MASTER), ('creator', second.relation_id))]
    with pytest.raises(ValueError, match='disconnected'):
        compile_rows(graph(second, edges=edges), 'mapper_user_b2yi65.TARGET_CRM_ID')


def test_passthrough_that_is_not_joined_does_not_rebind():
    with pytest.raises(ValueError, match='disconnected'):
        compile_rows(graph(edges=[]), 'mapper_user_b2yi65.TARGET_CRM_ID')


def test_repeated_passthrough_occurrences_share_the_definition_contract():
    # 07-Opportunities joins USER_MASTER twice: "mu" (owner) and "createuser" (creator).
    occurrences = [RelationNode(relation_id=f'sql-cte-instance:{USER_MASTER}:{alias}', alias=alias,
                                kind=RelationNodeKind.DERIVED_SOURCE, definition_relation_id=USER_MASTER)
                   for alias in ('mu', 'createuser')]
    edges = [RelationEdge(edge_id=node.alias, left_relation_id=SOURCE, right_relation_id=node.relation_id, join_type='LEFT',
                          conditions=[RelationshipConditionItem(left_column='Owner', operator='=', right_column='SOURCE_CRM_ID')])
             for node in occurrences]
    compiled = compile_rows(graph(*occurrences, edges=edges), 'mu.TARGET_CRM_ID', 'createuser.TARGET_CRM_ID')
    assert 'mu.TARGET_CRM_ID AS OWNER_0' in compiled.canonical_preview_sql
    assert 'createuser.TARGET_CRM_ID AS OWNER_1' in compiled.canonical_preview_sql
    # Two joined roles of one master table: an unjoined MAPPER_USER binding stays ambiguous.
    with pytest.raises(ValueError, match='disconnected'):
        compile_rows(graph(*occurrences, edges=edges), 'mapper_user_b2yi65.TARGET_CRM_ID')


def test_commented_out_sql_in_join_predicate_is_not_query_level():
    # The uploaded script ends with "-- WHERE ( ... )"; the parser carries it on the last join.
    edges = [RelationEdge(edge_id='owner', left_relation_id=SOURCE, right_relation_id=USER_MASTER, join_type='LEFT',
                          additional_predicate="cte_source.Owner = cte_user_master.SOURCE_CRM_ID "
                                               "AND NOT cte_user_master.FIRST_NAME LIKE '%Test%' "
                                               "/* WHERE ( */ /* \"Legacy\" IS NOT NULL */ /* ) */ -- SELECT 1")]
    compiled = compile_rows(graph(edges=edges), 'cte_user_master.TARGET_CRM_ID')
    assert "NOT cte_user_master.FIRST_NAME LIKE '%Test%'" in compiled.canonical_preview_sql
    assert 'WHERE (' not in compiled.canonical_preview_sql


@pytest.mark.parametrize('predicate', [
    'cte_source.Owner IN ( SELECT SOURCE_CRM_ID FROM D.M.MAPPER_USER )',
    # Comment markers inside string literals must not hide the SQL between them.
    "cte_source.Owner = '/*' AND cte_source.Owner IN ( SELECT 1 ) AND '*/' = ''",
])
def test_real_query_level_sql_in_join_predicate_is_still_rejected(predicate):
    edges = [RelationEdge(edge_id='owner', left_relation_id=SOURCE, right_relation_id=USER_MASTER,
                          join_type='LEFT', additional_predicate=predicate)]
    with pytest.raises(ValueError, match='Query-level SQL is not allowed inside join predicate'):
        compile_rows(graph(edges=edges), 'cte_user_master.TARGET_CRM_ID')


@pytest.mark.parametrize('bind_master_tables', [False, True])
def test_uploaded_passthrough_master_script_compiles_end_to_end(bind_master_tables):
    """Real parser -> frontend Apply -> compiler, as the builder runs an upload."""
    from tests.unit.core.test_sql_upload_real_fixture import ROOT, compile_frontend_rows, run_frontend
    from app.core.sql_parser import parse_sql_document

    text = (ROOT / 'services/sttm-builder/tests/fixtures/Dynamics passthrough masters 01-HHs.sql').read_text(encoding='utf-8-sig')
    parsed = parse_sql_document(text).to_dict()
    references = [dict(raw_identifier=name, resolved_fqn=name, reference_role='source', resolution_status='resolved',
                       catalog_status='available', semantic_status='lookup_failed') for name in parsed['source_tables']]
    result = run_frontend(dict(asset_id='passthrough-masters', parsed_summary=parsed,
                               import_preview=dict(sql=text, table_references=references)))
    nodes = {node['alias']: node for node in result['graph']['nodes']}
    for name in ('cte_user_master', 'cte_household_master', 'cte_referral_master'):
        assert nodes[name]['kind'] == 'DERIVED_SOURCE' and not nodes[name].get('output_columns')
    if bind_master_tables:
        # Rows bound to the selected-but-unjoined master tables, as Automap or a manual pick can produce.
        table_alias = {node['relation_id'].rsplit('.', 1)[-1]: alias for alias, node in nodes.items()
                       if node['kind'] == 'PHYSICAL_TABLE'}
        swap = {'cte_user_master.': table_alias['MAPPER_USER'] + '.',
                'cte_household_master.': table_alias['MAPPER_HH_MASTER'] + '.',
                'cte_referral_master.': table_alias['MAPPER_REFERRAL_MASTER'] + '.'}
        for row in result['state']['mappings']:
            for old, new in swap.items():
                row['sourceColumns'] = [value.replace(old, new) for value in row['sourceColumns']]
                row['expression'] = row['expression'].replace(old, new) if row['expression'] else row['expression']
    compiled = compile_frontend_rows(result)
    sql = compiled.canonical_preview_sql
    # The readable preview names each CTE by its script name.
    for projection in ('USER_MASTER.TARGET_CRM_ID AS "OwnerId"',
                       'HOUSEHOLD_MASTER.TARGET_CRM_HOUSEHOLD_SOURCE_SYSTEM_ID AS "DoSeparate__FinServ__SourceSystemId__c"',
                       'REFERRAL_MASTER.SALESFORCE_ID AS "Referral__c"',
                       'LEFT JOIN USER_MASTER\n  ON SOURCE.Owner = USER_MASTER.SOURCE_CRM_ID'):
        assert projection in sql
    assert "AND NOT REFERRAL_MASTER.LEGACY_ID__C LIKE '%CustodianReferralNetwork%'\n  )" in sql
    assert 'IS NOT NULL' not in sql
    assert not any(f'JOIN SAMPLE_MIG_DB.SCH_DYNAMICS_SAMPLE_MASTER.{table}' in sql
                   for table in ('MAPPER_USER', 'MAPPER_HH_MASTER', 'MAPPER_REFERRAL_MASTER'))
    assert {name.upper().lstrip('$') for name in compiled.unresolved_placeholders} == {'TRANSACTIONFIRMID', 'HHRECORDTYPE'}
