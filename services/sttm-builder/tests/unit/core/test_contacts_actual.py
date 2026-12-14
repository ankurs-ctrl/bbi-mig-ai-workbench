from pathlib import Path
from app.core.sql_parser import parse_sql_document
from app.schema.mapping_sql import MappingSqlCompileRequest, MappingSqlMappingItem
from app.core.mapping_sql import MappingSqlService
from sqlglot import parse_one,exp
from test_sql_upload_real_fixture import run_frontend


def test_exact_contacts_full_compilation():
    sql=(Path(__file__).resolve().parents[2]/'fixtures/sql_upload/contacts_actual.sql').read_text()
    # Explicit fixture context only; original query/predicates remain unchanged.
    parsed=parse_sql_document('USE DATABASE FFP_HDP_CRM_MIG_DB_UAT; USE SCHEMA SCH_DYNAMICS_FTPITT_BBI;\n'+sql).to_dict()
    result=run_frontend({'asset_id':'contacts-actual','parsed_summary':parsed,'import_preview':{'sql':sql}})
    rows=result['state']['mappings']
    assert len(rows)==49
    assert len(result['workspace']['derivedSources'])==4
    assert len(result['workspace']['relationships'])==7
    request=MappingSqlCompileRequest(relation_graph=result['graph'],driving_relation_id=result['state']['drivingTableId'],
        mappings=[MappingSqlMappingItem(target_column=r['targetColumn'],target_sql_name=r.get('targetSqlName'),
        target_type=r['targetType'],source_columns=r['sourceColumns'],expression=r['expression'],mapping_mode=r['mappingMode'],
        constant_value=r['constantValue'],rule=r['rule'])for r in rows],validate_with_explain=False,allow_unresolved_placeholders=True)
    for row in request.mappings:
        MappingSqlService(session=None,analyst_client=None).compile(request.model_copy(update={'mappings':[row]}))
    compiled=MappingSqlService(session=None,analyst_client=None).compile(request)
    query=parse_one(compiled.generated_sql,read='snowflake')
    assert len(query.expressions)==49 and len(query.args['joins'])==7
    assert 'ADDRESS1_COUNTRY' in query.args['joins'][2].sql().upper()
    assert 'OTHERADDRESS_COUNTRY' not in query.args['joins'][2].sql().upper()
    assert {'Import Notes','IndvAccount.FinServ__Status__c'} <= {item.alias for item in query.expressions}
    special=next(row for row in rows if row['targetColumn']=='xxxIndv_ACCOUNT_FinServ__SourceSystemID__c')
    assert any('HEADOFHOUSEHOLD' in item.upper() and '.' in item for item in special['sourceColumns'])


def test_contacts_values_from_household_allow_ready_compilation():
    import re
    root=Path(__file__).resolve().parents[5]
    original=(root/'services/sttm-builder/tests/fixtures/sql_upload/contacts_actual.sql').read_text()
    declarations=(root/'services/sttm-builder/tests/fixtures/sql_upload/contacts_household_test_values.sql').read_text()
    parsed=parse_sql_document('USE DATABASE FFP_HDP_CRM_MIG_DB_UAT;USE SCHEMA SCH_DYNAMICS_FTPITT_BBI;'+declarations+original).to_dict()
    result=run_frontend({'asset_id':'contacts-household-values','parsed_summary':parsed,'import_preview':{'sql':original}})
    # Only explicit supplied test values; no lookup or business predicate changes.
    from types import SimpleNamespace
    from test_sql_upload_real_fixture import compile_frontend_rows
    values=[SimpleNamespace(attribute_name=b['name'],attribute_value=b['resolved_value'],attribute_type=b['inferred_type'])for b in parsed['variable_bindings']]
    graph=MappingSqlService.with_project_values(__import__('app.schema.sttm_builder',fromlist=['RelationGraphContext']).RelationGraphContext.model_validate(result['graph']),values)
    rows=result['state']['mappings']
    request=MappingSqlCompileRequest(relation_graph=graph,driving_relation_id=result['state']['drivingTableId'],
        mappings=[MappingSqlMappingItem(target_column=r['targetColumn'],target_sql_name=r.get('targetSqlName'),target_type=r['targetType'],
        source_columns=r['sourceColumns'],expression=r['expression'],mapping_mode=r['mappingMode'],constant_value=r['constantValue'],rule=r['rule'])for r in rows],
        validate_with_explain=False)
    compiled=MappingSqlService(session=None,analyst_client=None).compile(request)
    assert compiled.ready and compiled.valid and not compiled.unresolved_placeholders


def test_contacts_quoted_targets_survive_typed_snapshot_roundtrip():
    import json
    from app.schema.workspace_context import WorkbenchContextSnapshotV2
    sql=(Path(__file__).resolve().parents[2]/'fixtures/sql_upload/contacts_actual.sql').read_text()
    parsed=parse_sql_document('USE DATABASE FFP_HDP_CRM_MIG_DB_UAT; USE SCHEMA SCH_DYNAMICS_FTPITT_BBI;'+sql).to_dict()
    result=run_frontend({'asset_id':'contacts-reopen','parsed_summary':parsed,'import_preview':{'sql':sql}})
    snapshot=WorkbenchContextSnapshotV2.model_validate(result['snapshot'])
    reopened=WorkbenchContextSnapshotV2.model_validate_json(snapshot.model_dump_json())
    request=MappingSqlCompileRequest(relation_graph=reopened.relation_graph,
        driving_relation_id=result['state']['drivingTableId'],validate_with_explain=False,allow_unresolved_placeholders=True,
        mappings=[MappingSqlMappingItem.model_validate(row.model_dump())for row in reopened.mapping_rows])
    compiled=MappingSqlService(session=None,analyst_client=None).compile(request)
    assert len(parse_one(compiled.generated_sql,read='snowflake').expressions)==49
    quoted={row.target_column:row.model_extra.get('target_sql_name')for row in reopened.mapping_rows}
    assert quoted['Import Notes']=='"Import Notes"'
    assert quoted['IndvAccount.FinServ__Status__c']=='"IndvAccount.FinServ__Status__c"'


def test_ambiguous_visible_head_of_household_is_rejected():
    from copy import deepcopy
    sql=(Path(__file__).resolve().parents[2]/'fixtures/sql_upload/contacts_actual.sql').read_text()
    parsed=parse_sql_document('USE DATABASE FFP_HDP_CRM_MIG_DB_UAT;USE SCHEMA SCH_DYNAMICS_FTPITT_BBI;'+sql).to_dict()
    owner=next(item for item in parsed['ctes']if item['name']=='JimsContacts')
    alternate=deepcopy(owner);alternate.update(name='AlternateContacts',scope_id='alternate-scope')
    parsed['ctes'].append(alternate)
    outer=next(item for item in parsed['query_scopes']if not item['parent_scope_id'])
    outer['relations'].append({'relation_instance_id':'alternate-instance','source_scope_id':'alternate-scope',
        'relation_name':'AlternateContacts','alias':'alt','alias_sql':'alt'})
    result=run_frontend({'asset_id':'ambiguous','parsed_summary':parsed,'import_preview':{'sql':sql}},expected_error='Ambiguous unqualified SQL column')
    assert 'Ambiguous' in result['error']
