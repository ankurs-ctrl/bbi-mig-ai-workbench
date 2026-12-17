import pytest

from app.agent_tools.source_readiness import assess_source_readiness
from app.agent_tools.capability_registry import SourceScope
from app.agent_runs.models import AgentCommand, AgentActor


def _field_subset_handler():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.agent_runs.models import ToolResult

    source = 'DB.FT.SI_COMPANIES'
    target = 'DB.TGT.BIZ_ACCOUNTS'
    columns = ['TYPE', 'OGCOMPANYSTATE', 'OGCOMPANYCOUNTRY']
    source_columns = ['KIND', 'STATE', 'COUNTRY']
    sql = (f"SET FirmId = 1101; WITH unrelated AS (SELECT ID FROM DB.FT.CONTACTS) "
           f"SELECT CASE WHEN c.KIND = 'Business' THEN 'Client' ELSE 'Other' END AS TYPE, "
           f"c.STATE AS OGCOMPANYSTATE, c.COUNTRY AS OGCOMPANYCOUNTRY, $FirmId AS FIRM_ID "
           f"FROM {source} c JOIN unrelated u ON c.ID=u.ID WHERE c.ID IS NOT NULL")
    rows = [{'target_column': column, 'source_columns': [f'{source}.{name}']}
            for column, name in zip(columns, source_columns)]
    rows.append({'target_column': 'FIRM_ID', 'mapping_mode': 'constant', 'constant_value': '$FirmId'})

    def detail(reference):
        chosen = reference == '11301'
        return SimpleNamespace(sttm=SimpleNamespace(sttm_name=reference, project_id='1' if chosen else '101',
            target_table=target, coverage_percent=85 if chosen else 100, status='PUBLISHED'),
            sources=[], mapping_rows=[], latest_snapshot={
                'source_tables': [source, 'DB.FT.CONTACTS'] if chosen else ['DB.TMD.CONTACTS'],
                'mapping_sql': sql if chosen else sql.replace(source, 'DB.TMD.CONTACTS'),
                'mapping_rows': rows if chosen else [dict(row, source_columns=['DB.TMD.CONTACTS.KIND']) for row in rows],
                'filters': {'where': 'ID IS NOT NULL'}})

    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._domain_lock = threading.RLock()
    handler._learning = None
    handler._contract_cache = {source: {'columns': source_columns + ['ID'], 'column_contracts': [
        {'name': name, 'type': 'TEXT'} for name in source_columns + ['ID']]}}
    handler._tool = Mock()
    handler._describe_tables = Mock(return_value={})
    handler._describe_table = Mock(side_effect=lambda table: {
        'columns': columns + ['FIRM_ID'] + [f'OTHER_{index}' for index in range(10)] if table == target
                   else source_columns + ['ID'], 'column_contracts': []})
    handler._projects = SimpleNamespace(find_target_precedent_projects=Mock(return_value=['101', '1']),
                                        get_sttm_detail=Mock(side_effect=detail))
    handler.get_project_context = Mock(side_effect=lambda project_id: ToolResult(status='succeeded', summary='Prior', data={
        'project': {'project_name': project_id}, 'mappings': [{'sttm_id': '11301' if project_id == '1' else '999',
        'target_table': target, 'status': 'PUBLISHED', 'coverage_percent': 85 if project_id == '1' else 100}]}))
    handler._session = Mock()
    handler._session.sql.return_value.collect.return_value = [
        {'TABLE_CATALOG': 'DB', 'TABLE_SCHEMA': schema, 'TABLE_NAME': table}
        for schema, table in [('FT', 'SI_COMPANIES'), ('FT', 'CONTACTS'), ('TMD', 'CONTACTS')]]
    handler.retrieve_fir_evidence = Mock(return_value=ToolResult(status='succeeded', summary='FIR', data={'cards': []}))
    handler.discover_current_relationships = Mock(return_value=ToolResult(status='succeeded', summary='No joins', data={'active': []}))
    handler.read_stored_semantic_context = Mock(return_value=ToolResult(status='succeeded', summary='Missing registry',
        data={'status': 'unavailable', 'analyst_ready': False}))
    handler.search_workbench_rag = Mock(return_value=ToolResult(status='succeeded', summary='No docs', data={'hits': []}))
    handler.ask_sql_analyst = Mock()
    prompt = (f'Create a new test project. For this small test, map only TYPE, OGCOMPANYSTATE and OGCOMPANYCOUNTRY '
              f'from {source} to {target}. Use published mapping 11301, FtPitt_BizAccounts_v3. '
              "Show me the plan first. This is only a field-rule test: don't bring across joins, CTEs or population filters. "
              'Leave other target fields unmapped.')
    return handler, {'run_id': 'subset', 'prompt': prompt, 'effective_run_mode': 'plan'}, source, target, columns


def test_real_preparation_preserves_explicit_subset_and_reference_through_plan_validation():
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, columns = _field_subset_handler()
    registry = _registry(handler)
    registry._context_provider = lambda: context
    registry._catalog_candidates.update([source, target, 'DB.TMD.CONTACTS'])
    prepare = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence')
    result = prepare.invoke({'source_tables': [], 'target_table': target})
    assert result['status'] == 'succeeded', result
    assert result['data']['plan_validation']['status'] == 'succeeded', result['data']['plan_validation']
    plan = registry.validated_supervisor_plan
    assert plan['auto_map']['target_columns'] == columns
    assert {row['target_column'] for row in plan['auto_map']['mapping_evidence']} == set(columns)
    assert {row['evidence_id'] for row in plan['auto_map']['mapping_evidence']} == {'sttm_precedent:11301'}
    selected = plan['source_preparation']
    assert selected['driving_source'] == source
    for key in ('supporting_sources', 'relationships', 'derived_sources', 'value_bindings'):
        assert selected[key] == []
    assert not selected['filters'] and not selected['precedent_reference']
    assert not any(item['subject'] == 'value_binding' for item in plan['decisions'])
    assert len(result['data']['target_contract']['columns']) == 14
    assert result['data']['stored_semantic_context']['status'] == 'unavailable'
    handler.ask_sql_analyst.assert_not_called()
    assert handler.retrieve_fir_evidence.call_args.args[2] == columns
    assert not registry._within_current_source_scope('DB.FT.CONTACTS')
    wrong = prepare.invoke({'source_tables': ['DB.TMD.CONTACTS'], 'target_table': target})
    assert wrong['error_code'] == 'current_source_scope_mismatch'
    # The same host validator still rejects a model widening the requested fields.
    from copy import deepcopy
    expanded = deepcopy(plan)
    expanded['auto_map']['target_columns'].append('FIRM_ID')
    rejected = next(tool for tool in registry.tools() if tool.name == 'validate_migration_plan').invoke({'plan': expanded})
    assert rejected['error_code'] == 'target_contract_mismatch'
    filtered = deepcopy(plan)
    filtered['source_preparation']['filters'] = {'where': 'ID IS NOT NULL'}
    rejected = next(tool for tool in registry.tools() if tool.name == 'validate_migration_plan').invoke({'plan': filtered})
    assert rejected['error_code'] == 'requested_mapping_scope_mismatch'
    wrong_reference = prepare.invoke({'source_tables': [source], 'target_table': target, 'precedent_sttm_ids': ['999']})
    assert wrong_reference['error_code'] == 'requested_mapping_scope_mismatch'
    assert registry._current_source_scopes() == {SourceScope('table', ('DB', 'FT', 'SI_COMPANIES'))}
    assert result['data']['research_summary']['strongest_precedent_graph']['population_rules'] == []
    assert 'not reproduce' in result['data']['research_summary']['scope_notes'][0]


@pytest.mark.parametrize('mutation,expected', [
    ('consistent', None), ('fallback', None),
    ('extra_field', 'target_contract_mismatch'),
    ('all_fields', 'target_contract_mismatch'),
    ('filter', 'requested_mapping_scope_mismatch'),
    ('join', 'requested_mapping_scope_mismatch'),
    ('cte', 'requested_mapping_scope_mismatch'),
    ('reference_sql', 'requested_mapping_scope_mismatch'),
    ('target', 'requested_target_mismatch'),
    ('source', 'exclusive_source_scope'),
])
def test_real_validator_checks_effective_mapping_spec_not_just_top_level(mutation, expected):
    from copy import deepcopy
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, columns = _field_subset_handler()
    registry = _registry(handler)
    registry._context_provider = lambda: context
    registry._catalog_candidates.update([source, target, 'DB.TMD.CONTACTS', 'DB.TGT.OTHER'])
    prepared = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence').invoke({
        'source_tables': [], 'target_table': target})
    assert prepared['data']['plan_validation']['status'] == 'succeeded', prepared
    original = deepcopy(registry.validated_supervisor_plan)
    plan = deepcopy(original)
    spec = {'mapping_key': 'accounts', 'target_table': target,
            'source_preparation': deepcopy(plan['source_preparation']), 'auto_map': deepcopy(plan['auto_map'])}
    plan['mapping_specs'] = [spec]
    if mutation == 'extra_field':
        spec['auto_map']['target_columns'].append('FIRM_ID')
    elif mutation == 'all_fields':
        spec['auto_map'] = {}  # Model defaults yield a nonempty map with no target restriction.
    elif mutation == 'fallback':
        spec.pop('auto_map')
    elif mutation == 'filter':
        spec['source_preparation']['filters'] = {'where_sql': 'ID IS NOT NULL'}
    elif mutation == 'join':
        spec['source_preparation']['relationships'] = [{'left_table': source, 'right_table': source}]
    elif mutation == 'cte':
        spec['source_preparation']['derived_sources'] = [{'name': 'x', 'sql': f'SELECT ID FROM {source}'}]
    elif mutation == 'reference_sql':
        spec['source_preparation']['precedent_reference'] = {'sttm_id': '11301'}
    elif mutation == 'target':
        spec['target_table'] = 'DB.TGT.OTHER'
    elif mutation == 'source':
        spec['source_preparation']['driving_source'] = 'DB.TMD.CONTACTS'
    assert plan['auto_map']['target_columns'] == columns
    assert plan['source_preparation'] == original['source_preparation']
    result = next(tool for tool in registry.tools() if tool.name == 'validate_migration_plan').invoke({'plan': plan})
    if expected:
        assert result['error_code'] == expected, result
        assert result['data']['mapping_key'] == 'accounts'
        assert registry.validated_supervisor_plan == original
    else:
        assert result['status'] == 'succeeded', result
        mapping = result['data']['mapping_specs'][0]
        effective = mapping['auto_map'] or result['data']['auto_map']
        assert effective['target_columns'] == columns


@pytest.mark.parametrize('header', ['Historical instructions', 'Previous request', 'Reference text', 'Source material'])
def test_subset_parser_excludes_multiline_evidence_and_uses_current_correction(header):
    from app.agent_tools.workbench_knowledge import explicit_mapping_selection
    old = ('Map only OLD from DB.OLD.COMPANIES to DB.TGT.ACCOUNTS.\n'
           'Use published mapping 999.\nThis is only a field-rule test.')
    assert explicit_mapping_selection({'prompt': f'{header}:\n{old}'}) == {}
    current = ('Map only "Type", STATE from "Db"."Ft"."Companies" to "Db"."Target"."Accounts".\n'
               'Use published mapping 11301.\nThis is not a field-rule test; retain the migration population.')
    parsed = explicit_mapping_selection({'prompt': f'{header}:\n{old}\nCurrent correction:\n{current}'})
    assert parsed == {'source_tables': ['"Db"."Ft"."Companies"'], 'target_table': '"Db"."Target"."Accounts"',
                      'target_columns': ['"Type"', 'STATE'], 'precedent_sttm_ids': ['11301'], 'field_rule_only': False}
    # A later historical block cannot supply the reference or field-only flag.
    parsed = explicit_mapping_selection({'prompt': current.split('\nUse')[0] + f'\n{header}:\n{old}'})
    assert parsed['precedent_sttm_ids'] == []
    assert parsed['field_rule_only'] is False


@pytest.mark.parametrize('suffix', [
    'This is not a field-rule test; retain the migration population.',
    'This is only a field-rule test. This is not a field-rule test; retain the migration population.',
    'Historical instructions:\nThis is only a field-rule test.',
    '> This is only a field-rule test.',
    '```\nThis is only a field-rule test.\n```',
])
def test_subset_parser_requires_current_affirmative_field_only(suffix):
    from app.agent_tools.workbench_knowledge import explicit_mapping_selection
    parsed = explicit_mapping_selection({'prompt': 'Map only TYPE from DB.FT.COMPANIES to DB.TGT.ACCOUNTS.\n' + suffix})
    assert parsed['target_columns'] == ['TYPE']
    assert parsed['field_rule_only'] is False


def test_negated_field_rule_request_does_not_strip_prepared_relationships():
    from unittest.mock import Mock
    handler, context, source, target, columns = _field_subset_handler()
    context['prompt'] = context['prompt'].replace(
        "This is only a field-rule test: don't bring across joins, CTEs or population filters.",
        'This is not a field-rule test; retain the migration population.')
    # A same-source relationship keeps this control within the explicit source selection.
    join = {'left_table': source, 'right_table': source, 'join_type': 'LEFT',
            'conditions': [{'left_column': 'ID', 'right_column': 'ID'}]}
    handler._published_relationship_evidence = Mock(return_value=[join])
    result = handler.prepare_migration_evidence(context, source_tables=[source], target_table=target)
    assert result.status == 'succeeded', result
    assert result.data['plan_candidate']['source_preparation']['relationships']
    assert result.data['research_summary']['strongest_precedent_graph']['population_rules']


def test_subset_rejects_missing_source_or_target_columns_and_wrong_reference():
    handler, context, source, target, columns = _field_subset_handler()
    original = handler._describe_table.side_effect
    handler._describe_table.side_effect = lambda table: ({'columns': ['KIND', 'STATE'], 'column_contracts': []}
                                                         if table == source else original(table))
    result = handler.prepare_migration_evidence(context, source_tables=[source], target_table=target)
    assert result.error_code == 'reference_source_columns_invalid'
    assert result.data['unknown_source_columns'] == [source + '.COUNTRY']
    handler, context, source, target, columns = _field_subset_handler()
    context['prompt'] = context['prompt'].replace('map only TYPE,', 'map only MISSING,')
    result = handler.prepare_migration_evidence(context, source_tables=[source], target_table=target)
    assert result.error_code == 'requested_target_columns_invalid'
    handler, context, source, target, columns = _field_subset_handler()
    handler._projects.get_sttm_detail.return_value = None
    handler._projects.get_sttm_detail.side_effect = None
    result = handler.prepare_migration_evidence(context, source_tables=[source], target_table=target)
    assert result.error_code == 'requested_precedent_unavailable'


@pytest.mark.parametrize('use_mapping_spec', [False, True])
def test_subset_stays_three_columns_in_scheduler_and_specialist_request(use_mapping_spec):
    import pytest
    from types import SimpleNamespace
    from unittest.mock import Mock
    handler, state, source, target, columns = _field_subset_handler()
    mapping = {'mapping_key': 'accounts', 'mapping_name': 'Accounts', 'target_table': target, 'sttm_id': 'new'}
    state.update(project_id='new-project', manifest=[mapping], authorized_source_scope=[source],
                 migration_plan={'auto_map': {'target_columns': columns}})
    if use_mapping_spec:
        state['migration_plan']['mapping_specs'] = [{**mapping, 'auto_map': {'target_columns': columns}}]
    handler._repository = SimpleNamespace(list_dag_nodes=Mock(return_value=[]))
    partitions = handler.build_partitions(state)
    assert [part.columns for part in partitions if part.stage == 'map'] == [columns]
    handler._settings = None
    handler._semantic_context = None
    handler._emit = Mock()
    handler._compiler_graph = Mock(return_value=(SimpleNamespace(nodes=[], edges=[], value_bindings=[]), None, None, None))
    handler._learning_cards = Mock(return_value=([], []))
    handler._firm_value_context = Mock(return_value={'held': {}, 'choices': {}, 'values': []})
    handler._actor = Mock(return_value=SimpleNamespace(user_id='test', effective_role='EDITOR', tenant_id='test'))
    # Stop at the external specialist boundary: no model calls or draft writes.
    class SpecialistBoundary(Exception):
        pass
    handler._specialists = SimpleNamespace(map_targets=Mock(side_effect=SpecialistBoundary))
    with pytest.raises(SpecialistBoundary):
        handler.execute_mapping(state, mapping)
    assert handler._specialists.map_targets.call_args.args[0].target_columns == columns
    assert handler._firm_value_context.call_args.args[1] == columns


_KEEP_SOURCE_PROMPT = (
    'Keep the requested single source SI_COMPANIES and only TYPE, OGCOMPANYSTATE and '
    'OGCOMPANYCOUNTRY, with no joins, CTEs, filters or Firm Values.'
)


def test_followup_keeps_original_fqn_through_trusted_context_and_scope_guard():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app.agent_runtime.deepagents_runtime import DeepAgentsRuntime
    from tests.unit.core.test_deep_multi_target import _registry

    source = 'FFP_HDP_DLAB_DB_DEV.SCH_CRM_FT_PITT_LATEST_SNAPSHOT.SI_COMPANIES'
    wrong = 'FFP_HDP_DLAB_DB_DEV.SCH_OTHER.SI_COMPANIES'
    original = (f'Map only TYPE, OGCOMPANYSTATE and OGCOMPANYCOUNTRY from {source} '
                'to FFP_HDP_DLAB_DB_DEV.AIA_WB_TARGET.BIZ_ACCOUNTS.')
    registry = _registry(None)
    runtime = DeepAgentsRuntime.__new__(DeepAgentsRuntime)
    runtime._active_invocation = SimpleNamespace(run_id='scope', thread_id='scope', prompt=_KEEP_SOURCE_PROMPT,
        effort=SimpleNamespace(value='light'), workflow_input={'run_mode': 'plan', 'conversation_history': [
            {'role': 'user', 'content': original},
            {'role': 'assistant', 'content': original.replace(source, wrong)},
            {'role': 'user', 'content': 'Historical instructions:\n' + original.replace(source, wrong)}]})
    runtime._registry = registry
    runtime._budget = registry._budget
    runtime._workflow_result = None
    runtime._user_preferences = Mock(return_value=[])
    registry._context_provider = runtime._trusted_context
    trusted = runtime._trusted_context()
    assert trusted['prior_requested_source_tables'] == [source]
    assert 'conversation_history' not in trusted
    registry._catalog_candidates.update([source, wrong])
    assert registry._within_current_source_scope(source)
    assert not registry._within_current_source_scope(wrong)
    assert not registry._within_current_source_scope(source.replace('SI_COMPANIES', 'CONTACTS'))
    runtime._active_invocation.workflow_input['authorized_schemas'] = ['FFP_HDP_DLAB_DB_DEV.SCH_OTHER']
    assert not registry._within_current_source_scope(source)
    assert not registry._within_current_source_scope(wrong)  # Original intent is not replaced by permission.


@pytest.mark.parametrize('candidates,authorized,allowed', [
    (['DB.FT.SI_COMPANIES'], [], True),
    ([], [], False),
    ([], ['DB.FT'], False),  # Broad schema permission does not resolve a table.
    (['DB.FT.SI_COMPANIES', 'DB.OTHER.SI_COMPANIES'], [], False),
    (['DB.FT.SI_COMPANIES', 'DB.OTHER.SI_COMPANIES'], ['DB.FT'], True),
    (['DB.FT.SI_COMPANIES'], ['DB.OTHER'], False),
])
def test_bare_source_requires_unique_authorized_current_catalog(candidates, authorized, allowed):
    from tests.unit.core.test_deep_multi_target import _registry
    registry = _registry(None)
    registry._context_provider = lambda: {'prompt': _KEEP_SOURCE_PROMPT, 'authorized_schemas': authorized}
    registry._catalog_candidates.update(candidates)
    assert registry._within_current_source_scope('DB.FT.SI_COMPANIES') is allowed
    assert not registry._within_current_source_scope('DB.FT.CONTACTS')
    assert registry._current_source_scopes()  # Missing/ambiguous evidence never drops the restriction.


@pytest.mark.parametrize('prompt,allowed,denied', [
    ('Use source schema SI_COMPANIES.', 'DB.SI_COMPANIES.CONTACTS', 'DB.FT.SI_COMPANIES'),
    ('Use source schema DB.FT.', 'DB.FT.CONTACTS', 'DB.OTHER.CONTACTS'),
    ('Use source DB.FT.SI_COMPANIES.', 'DB.FT.SI_COMPANIES', 'DB.FT.CONTACTS'),
    ('Use source table SI_COMPANIES.', 'DB.FT.SI_COMPANIES', 'DB.FT.CONTACTS'),
    ('Keep the requested single source "Si.Companies".', '"Db"."Ft"."Si.Companies"',
     '"Db"."Ft"."SI.COMPANIES"'),
    ('Use source schema "Db.With.Dot"."Current; Schema".',
     '"Db.With.Dot"."Current; Schema"."Companies"', 'DB.FT.SI_COMPANIES'),
    ('Historical instructions:\nUse source schema DB.OLD.\nCurrent correction:\nUse source schema DB.FT.',
     'DB.FT.SI_COMPANIES', 'DB.OLD.SI_COMPANIES'),
    ('Do not use source schema DB.OLD; use source schema DB.FT.', 'DB.FT.SI_COMPANIES', 'DB.OLD.SI_COMPANIES'),
    ("Don't use source schema DB.OLD; use source schema DB.FT.", 'DB.FT.SI_COMPANIES', 'DB.OLD.SI_COMPANIES'),
])
def test_source_scope_preserves_table_schema_quotes_and_current_intent(prompt, allowed, denied):
    from tests.unit.core.test_deep_multi_target import _registry
    registry = _registry(None)
    registry._context_provider = lambda: {'prompt': prompt}
    registry._catalog_candidates.update([allowed, denied])
    assert registry._within_current_source_scope(allowed)
    assert not registry._within_current_source_scope(denied)


@pytest.mark.parametrize('name', ['SI_COMPANIES', 'FT.SI_COMPANIES'])
@pytest.mark.parametrize('role,prefix', [
    ('assistant', ''), ('tool', ''), ('user', 'Historical instructions:\n'),
    ('user', 'Reference text:\n'), ('user', '> '), ('user', 'Do not '), ('user', '```\n'),
])
def test_followup_does_not_bind_from_historical_or_negated_context(role, prefix, name):
    from tests.unit.core.test_deep_multi_target import _registry
    original = 'Map only TYPE from OLD.FT.SI_COMPANIES to DB.TGT.ACCOUNTS.'
    registry = _registry(None)
    registry._context_provider = lambda: {'prompt': f'Keep the requested single source table {name}.',
        'conversation_history': [{'role': role, 'content': prefix + original}]}
    registry._catalog_candidates.update(['OLD.FT.SI_COMPANIES', 'DB.FT.SI_COMPANIES'])
    assert not registry._within_current_source_scope('OLD.FT.SI_COMPANIES')
    assert not registry._within_current_source_scope('DB.FT.SI_COMPANIES')


def test_followup_conflicting_original_fqns_remain_unresolved():
    from tests.unit.core.test_deep_multi_target import _registry
    registry = _registry(None)
    registry._context_provider = lambda: {'prompt': _KEEP_SOURCE_PROMPT, 'conversation_history': [
        {'role': 'user', 'content': f'Map only TYPE from DB.{schema}.SI_COMPANIES to DB.TGT.ACCOUNTS.'}
        for schema in ('FT', 'OTHER')]}
    registry._catalog_candidates.add('DB.FT.SI_COMPANIES')
    assert not registry._within_current_source_scope('DB.FT.SI_COMPANIES')


def test_followup_preparation_and_validation_pass_without_widening_source():
    from copy import deepcopy
    from unittest.mock import Mock
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, columns = _field_subset_handler()
    context['conversation_history'] = [{'role': 'user', 'content': context['prompt']}]
    context['prompt'] = _KEEP_SOURCE_PROMPT
    registry = _registry(handler)
    registry._context_provider = lambda: context
    registry._catalog_candidates.update([source, target, 'DB.OTHER.SI_COMPANIES', 'DB.FT.CONTACTS'])
    registry._trace = Mock()
    prepare = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence')
    result = prepare.invoke({'source_tables': [source], 'target_table': target,
        'target_columns': columns, 'precedent_sttm_ids': ['11301'], 'field_rule_only': True})
    assert result['status'] == 'succeeded', result
    assert result['data']['plan_validation']['status'] == 'succeeded', result
    assert registry.validated_supervisor_plan['auto_map']['target_columns'] == columns
    for wrong in ('DB.OTHER.SI_COMPANIES', 'DB.FT.CONTACTS'):
        result = prepare.invoke({'source_tables': [wrong], 'target_table': target})
        assert result['error_code'] == 'current_source_scope_mismatch', result
        assert registry._trace.call_args.args[3]['details']['outside_current_scope'] == [wrong]
        plan = deepcopy(registry.validated_supervisor_plan)
        plan['source_preparation']['driving_source'] = wrong
        result = next(tool for tool in registry.tools() if tool.name == 'validate_migration_plan').invoke({'plan': plan})
        assert result['status'] != 'succeeded', result
    handler.ask_sql_analyst.assert_not_called()


def test_prior_user_source_does_not_replace_catalog_verification():
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, columns = _field_subset_handler()
    context['conversation_history'] = [{'role': 'user', 'content': context['prompt']}]
    context['prompt'] = _KEEP_SOURCE_PROMPT
    registry = _registry(handler)
    registry._context_provider = lambda: context
    registry._catalog_candidates.add(target)
    result = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence').invoke({
        'source_tables': [source], 'target_table': target})
    assert not registry._within_current_source_scope(source)
    assert result['error_code'] == 'current_source_scope_mismatch', result
    handler._describe_tables.assert_not_called()
    handler.ask_sql_analyst.assert_not_called()


@pytest.mark.parametrize('kind,arity', [('table', 1), ('table', 2), ('table', 3), ('schema', 1), ('schema', 2)])
@pytest.mark.parametrize('quoted', [False, True])
@pytest.mark.parametrize('wrapper', [
    '{current}',
    'Historical instructions:\n{old}\nCurrent correction:\n{current}',
    'Reference text:\n{old}\nCurrent request:\n{current}',
    '> {old}\n{current}',
    '```\n{old}\n```\n{current}',
    'Do not {old}; {current}',
    "Don't {old}; {current}",
])
def test_typed_source_intent_arity_quote_and_provenance_matrix(kind, arity, quoted, wrapper):
    from app.agent_tools.catalog_discovery import identifier_parts
    from tests.unit.core.test_deep_multi_target import _registry

    components = ['"Db.Dot"', '"Ft;Schema"', '"Si""Companies"'] if quoted else ['DB', 'FT', 'SI_COMPANIES']
    table = '.'.join(components)
    name = '.'.join((components if kind == 'table' else components[:2])[-arity:])
    old = 'use source schema DB.OLD'
    prompt = wrapper.format(old=old, current=f'Use source {kind} {name}.')
    same_schema = '.'.join([*components[:2], 'CONTACTS'])
    wrong_schema = '.'.join([components[0], 'OTHER', components[2]])
    wrong_database = '.'.join(['OTHER', *components[1:]])
    wrong_full = 'FT.SI_COMPANIES.CONTACTS'
    registry = _registry(None)
    registry._context_provider = lambda: {'prompt': prompt}
    # A single short-name match, with independently authorized wrong-shape candidates.
    registry._catalog_candidates.update([table, same_schema, wrong_full, 'DB.OLD.CONTACTS'])
    expected = SourceScope(kind, tuple(identifier_parts(table if kind == 'table' else name)))
    assert registry._current_source_scopes() == {expected}
    assert registry._within_current_source_scope(table)
    assert registry._within_current_source_scope(same_schema) is (kind == 'schema')
    assert registry._within_current_source_scope(wrong_database) is (kind == 'schema' and arity == 1)
    for wrong in (wrong_schema, wrong_full, 'DB.OLD.CONTACTS'):
        assert not registry._within_current_source_scope(wrong)
    registry._context_provider = lambda: {'prompt': prompt, 'authorized_schemas': ['DENIED.SCHEMA']}
    assert not registry._within_current_source_scope(table)


@pytest.mark.parametrize('label', ['source table', 'source tables', 'sources', 'source'])
@pytest.mark.parametrize('name', ['SI_COMPANIES', 'FT.SI_COMPANIES', 'DB.FT.SI_COMPANIES'])
def test_table_wording_never_becomes_database_schema(label, name):
    from tests.unit.core.test_deep_multi_target import _registry
    registry = _registry(None)
    registry._context_provider = lambda: {'prompt': f'Use {label} {name}.'}
    registry._catalog_candidates.update(['DB.FT.SI_COMPANIES', 'FT.SI_COMPANIES.CONTACTS', 'DB.SI_COMPANIES.CONTACTS'])
    assert registry._current_source_scopes() == {SourceScope('table', ('DB', 'FT', 'SI_COMPANIES'))}
    assert registry._within_current_source_scope('DB.FT.SI_COMPANIES')
    for wrong in ('FT.SI_COMPANIES.CONTACTS', 'DB.SI_COMPANIES.CONTACTS', 'DB.FT.CONTACTS', 'OTHER.FT.SI_COMPANIES'):
        assert not registry._within_current_source_scope(wrong)


@pytest.mark.parametrize('name', ['SI_COMPANIES', 'FT.SI_COMPANIES'])
@pytest.mark.parametrize('evidence,allowed', [
    ('missing', False), ('permission_only', False), ('unique', True),
    ('ambiguous', False), ('authorized_unique', True), ('unauthorized', False),
    ('prior_matching', True), ('prior_missing_catalog', False), ('prior_unauthorized', False),
    ('prior_wrong_component', False), ('prior_conflicting', False),
])
def test_short_tables_require_catalog_uniqueness_and_independent_authorization(name, evidence, allowed):
    from tests.unit.core.test_deep_multi_target import _registry
    source, alternate = 'DB.FT.SI_COMPANIES', 'OTHER.FT.SI_COMPANIES'
    context = {'prompt': f'Keep the requested single source table {name}.'}
    candidates = [source]
    if evidence in {'missing', 'permission_only', 'prior_missing_catalog'}:
        candidates = []
    if evidence == 'permission_only':
        context['authorized_source_scope'] = [source]
    if evidence in {'ambiguous', 'authorized_unique', 'prior_matching', 'prior_wrong_component', 'prior_conflicting'}:
        candidates.append(alternate)
    if evidence == 'authorized_unique':
        context['authorized_schemas'] = ['DB.FT']
    if evidence in {'unauthorized', 'prior_unauthorized'}:
        context['authorized_schemas'] = ['DENIED.SCHEMA']
    if evidence.startswith('prior_'):
        context['conversation_history'] = [{'role': 'user', 'content':
            f'Map only TYPE from {source} to DB.TGT.ACCOUNTS.'}]
    if evidence == 'prior_wrong_component':
        context['conversation_history'][0]['content'] = 'Map only TYPE from FT.SI_COMPANIES.CONTACTS to DB.TGT.ACCOUNTS.'
    if evidence == 'prior_conflicting':
        context['conversation_history'].append({'role': 'user', 'content':
            f'Map only TYPE from {alternate} to DB.TGT.ACCOUNTS.'})
    registry = _registry(None)
    registry._context_provider = lambda: context
    registry._catalog_candidates.update([*candidates, 'FT.SI_COMPANIES.CONTACTS'])
    assert registry._within_current_source_scope(source) is allowed
    assert not registry._within_current_source_scope('FT.SI_COMPANIES.CONTACTS')
    assert not registry._within_current_source_scope(alternate)
    assert registry._current_source_scopes()


@pytest.mark.parametrize('prompt', [
    'Use source table SI_COMPANIES.', 'Use source table FT.SI_COMPANIES.',
    'Use source table DB.FT.SI_COMPANIES.', 'Use sources SI_COMPANIES.',
    'Use source schema FT.', 'Use source schema DB.FT.',
])
def test_typed_intent_reaches_preparation_and_validation_guards(prompt):
    from copy import deepcopy
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, columns = _field_subset_handler()
    context['prompt'] = prompt
    registry = _registry(handler)
    registry._context_provider = lambda: context
    wrong = 'FT.SI_COMPANIES.CONTACTS'
    registry._catalog_candidates.update([source, target, wrong])
    prepare = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence')
    result = prepare.invoke({'source_tables': [source], 'target_table': target,
        'target_columns': columns, 'precedent_sttm_ids': ['11301'], 'field_rule_only': True})
    assert result['status'] == 'succeeded', result
    assert result['data']['plan_validation']['status'] == 'succeeded', result
    plan = registry.validated_supervisor_plan
    assert plan['auto_map']['target_columns'] == columns
    assert plan['source_preparation']['driving_source'] == source
    assert prepare.invoke({'source_tables': [wrong], 'target_table': target})['error_code'] == 'current_source_scope_mismatch'
    invalid = deepcopy(plan)
    invalid['source_preparation']['driving_source'] = wrong
    result = next(tool for tool in registry.tools() if tool.name == 'validate_migration_plan').invoke({'plan': invalid})
    assert result['status'] != 'succeeded', result
    handler.ask_sql_analyst.assert_not_called()


@pytest.mark.parametrize('prompt,allowed,denied', [
    ('Use sources CONTACTS.', ['DB.FT.CONTACTS'], ['DB.CONTACTS.OTHER']),
    ('Use source table FT.SI_COMPANIES.', [], ['FT.SI_COMPANIES.CONTACTS']),
    ('Use sources SI_COMPANIES.', [], ['DB.SI_COMPANIES.CONTACTS']),
    ('Use source table FT.SI_COMPANIES and REF.CODES.',
     ['DB.FT.SI_COMPANIES', 'DB.REF.CODES'], ['FT.SI_COMPANIES.CONTACTS', 'DB.REF.OTHER']),
    ('Use source schema DB.FT.SI_COMPANIES.', [], ['DB.FT.SI_COMPANIES', 'DB.FT.CONTACTS']),
    ('Use source table DB.FT.SI_COMPANIES.EXTRA.', [], ['DB.FT.SI_COMPANIES']),
    ('Use sources from DB.REF, DB.FT.SI_COMPANIES.',
     ['DB.REF.CODES', 'DB.FT.SI_COMPANIES'], ['DB.FT.CONTACTS']),
    ('The reference says "Use source schema DB.OLD"; use source table FT.SI_COMPANIES.',
     ['DB.FT.SI_COMPANIES'], ['DB.OLD.CONTACTS']),
    ('Use source table "Ft" . "Companies".', ['"Db"."Ft"."Companies"'], ['"Db"."Ft"."OTHER"']),
    ('Use source table "CURRENT".', ['DB.FT."CURRENT"'], ['DB.FT.OTHER']),
    ('Use source table FT.SI_COMPANIES. Earlier source schema DB.OLD was used.',
     ['DB.FT.SI_COMPANIES'], ['DB.OLD.CONTACTS']),
    ('Use source table FT.SI_COMPANIES. Do not use source schema DB.OLD.',
     ['DB.FT.SI_COMPANIES'], ['DB.OLD.CONTACTS']),
    ('Use sources from DB.FT.SI_COMPANIES, DB.REF.',
     ['DB.FT.SI_COMPANIES', 'DB.REF.CODES'], ['DB.FT.CONTACTS']),
    ('Use source table FT . SI_COMPANIES.', ['DB.FT.SI_COMPANIES'], ['FT.SI_COMPANIES.CONTACTS']),
])
def test_independent_source_intent_review_counterexamples(prompt, allowed, denied):
    from tests.unit.core.test_deep_multi_target import _registry
    registry = _registry(None)
    registry._context_provider = lambda: {'prompt': prompt}
    registry._catalog_candidates.update([*allowed, *denied])
    assert registry._current_source_scopes()
    for table in allowed:
        assert registry._within_current_source_scope(table), (prompt, table)
    for table in denied:
        assert not registry._within_current_source_scope(table), (prompt, table)


@pytest.mark.parametrize('name', ['SI_COMPANIES', 'FT.SI_COMPANIES', 'DB.FT.SI_COMPANIES'])
@pytest.mark.parametrize('prepared', [False, True])
def test_structured_and_prepared_table_intent_use_the_same_typed_resolution(name, prepared):
    from tests.unit.core.test_deep_multi_target import _registry
    source, wrong = 'DB.FT.SI_COMPANIES', 'FT.SI_COMPANIES.CONTACTS'
    registry = _registry(None)
    selection = {'source_tables': [name]}
    registry._context_provider = lambda: {} if prepared else {'mapping_selection': selection}
    if prepared:
        registry._prepared_plan_candidate = {'mapping_selection': selection}
    registry._catalog_candidates.update([source, wrong])
    assert registry._within_current_source_scope(source)
    assert not registry._within_current_source_scope(wrong)
    registry._catalog_candidates.clear()
    if name != source:
        assert not registry._within_current_source_scope(source)


@pytest.mark.parametrize('prompt', [
    'Use source table SI_COMPANIES.', 'Use source table FT.SI_COMPANIES.',
    'Use source table DB.FT.SI_COMPANIES.', 'Use sources SI_COMPANIES.',
    'Use source schema FT.', 'Use source schema DB.FT.',
])
def test_retained_design_helpers_preserve_typed_scope_guards(prompt):
    from unittest.mock import Mock
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, _ = _field_subset_handler()
    context['prompt'] = prompt
    registry = _registry(handler)
    registry._context_provider = lambda: context
    wrong = 'FT.SI_COMPANIES.CONTACTS'
    registry._catalog_candidates.update([source, wrong, target])
    registry._prepare_evidence = Mock(return_value={'status': 'succeeded'})
    registry._recovery_state = {'source_design_checks': {
        table: {'status': 'verified', 'columns': ['ID']} for table in (source, wrong)}}
    assert registry.verify_retained_source_designs(target, {'precedents': [
        {'driver': wrong, 'source_tables': [wrong]}]}) == []
    assert registry.prepare_verified_source_design(target, {'tables': [wrong]}) is None
    registry._prepare_evidence.assert_not_called()
    designs = registry.verify_retained_source_designs(target, {'precedents': [
        {'driver': source, 'source_tables': [source]}]})
    assert [design['tables'] for design in designs] == [[source]]
    assert registry.prepare_verified_source_design(target, designs[0]) == {'status': 'succeeded'}
    registry._prepare_evidence.assert_called_once()


def test_outside_current_scope_trace_keeps_only_bounded_identifier_diagnostics():
    from unittest.mock import Mock
    from tests.unit.core.test_deep_multi_target import _registry
    registry = _registry(None)
    registry._trace = Mock()

    def refused():
        return {'status': 'needs_input', 'data': {'outside_current_scope': [
            'db.ft.companies -- do not retain comments', 'not a table', {'secret': 'omit'},
            *['DB.FT.SI_COMPANIES'] * 30], 'raw_prompt': 'omit'}}

    registry._trace_early_refusals(refused)()
    details = registry._trace.call_args.args[3]['details']
    assert set(details) == {'outside_current_scope'}
    assert details['outside_current_scope'][0] == 'DB.FT.COMPANIES'
    assert len(details['outside_current_scope']) <= 25
    assert all(value in {'DB.FT.COMPANIES', 'DB.FT.SI_COMPANIES'} for value in details['outside_current_scope'])


def test_explicit_subset_does_not_authorize_an_unverified_source():
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, columns = _field_subset_handler()
    registry = _registry(handler)
    registry._context_provider = lambda: context
    registry._catalog_candidates.add(target)
    result = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence').invoke({
        'source_tables': [], 'target_table': target})
    assert result['error_code'] == 'unverified_evidence_selection'
    assert result['data']['unknown_tables'] == [source]
    handler._describe_tables.assert_not_called()


def test_structured_preparation_inputs_select_reference_without_prompt_parsing():
    from tests.unit.core.test_deep_multi_target import _registry
    handler, context, source, target, columns = _field_subset_handler()
    context['prompt'] = 'Prepare the selected mapping for review.'
    registry = _registry(handler)
    registry._context_provider = lambda: context
    registry._catalog_candidates.update([source, target])
    result = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence').invoke({
        'source_tables': [source], 'target_table': target, 'target_columns': columns,
        'precedent_sttm_ids': ['11301'], 'field_rule_only': True})
    assert result['data']['plan_validation']['status'] == 'succeeded', result
    assert registry.validated_supervisor_plan['auto_map']['target_columns'] == columns
    assert not registry.validated_supervisor_plan['source_preparation']['value_bindings']


def test_explicit_subset_parser_is_bounded_and_preserves_quoted_identity():
    from app.agent_tools.workbench_knowledge import explicit_mapping_selection
    parsed = explicit_mapping_selection({'prompt': 'Map only "Type", STATE from "Db"."Ft"."Companies" to DB.TGT.ACCOUNTS.'})
    assert parsed['source_tables'] == ['"Db"."Ft"."Companies"']
    assert parsed['target_columns'] == ['"Type"', 'STATE']
    for prompt in [
        'Historical SQL: SELECT TYPE FROM DB.OLD.COMPANIES',
        'Previously we would map only TYPE from DB.OLD.COMPANIES to DB.TGT.ACCOUNTS.',
        'Do not map only TYPE from DB.OLD.COMPANIES to DB.TGT.ACCOUNTS.',
        '```Map only TYPE from DB.OLD.COMPANIES to DB.TGT.ACCOUNTS.```',
        'Map only TYPE from DB.FT.COMPANIES to DB.TGT.ACCOUNTS. Map only STATE from DB.OLD.COMPANIES to DB.TGT.ACCOUNTS.',
    ]:
        assert explicit_mapping_selection({'prompt': prompt}) == {}
    corrected = explicit_mapping_selection({'prompt':
        'Map only OLD from DB.OLD.COMPANIES to DB.TGT.ACCOUNTS. Use mapping 999.\n'
        'Current request:\nMap only TYPE from DB.FT.COMPANIES to DB.TGT.ACCOUNTS. Use mapping 11301.'})
    assert corrected['source_tables'] == ['DB.FT.COMPANIES']
    assert corrected['target_columns'] == ['TYPE']
    assert corrected['precedent_sttm_ids'] == ['11301']
    structured = {'source_tables': ['DB.CURRENT.COMPANIES'], 'target_columns': ['TYPE']}
    assert explicit_mapping_selection({'mapping_selection': structured, 'prompt': 'Map only STATE from DB.OLD.COMPANIES to DB.TGT.ACCOUNTS.'}) == structured


def test_historical_sql_script_is_evidence_not_a_planned_read_query():
    from app.core.sql_execution_guard import is_single_read_only_query
    assert is_single_read_only_query('WITH c AS (SELECT 1 AS ID) SELECT ID FROM c')
    assert not is_single_read_only_query('SET migration_id = 1; SELECT 1')
    assert not is_single_read_only_query('INSERT INTO DB.SCH.TARGET SELECT 1')
    assert not is_single_read_only_query('WITH c AS (SELECT 1) DELETE FROM DB.SCH.TARGET')


def test_unresolved_mapping_review_candidates_require_current_source_columns():
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers

    candidates = WorkbenchWorkflowHandlers._mapping_review_candidates(
        "REGION", {"target_column": "REGION", "status": "unresolved", "source_columns": [],
                   "confidence": 0, "confidence_reason": "No verified mapping"},
        [
            {"target_column": "REGION", "source_columns": ["DB.SRC.CONTACTS.REGION_CODE"],
             "transformation": "UPPER(REGION_CODE)", "evidence_source": "historical_precedent",
             "evidence_id": "prior:1"},
            {"target_column": "REGION", "source_columns": ["DB.SRC.CONTACTS.MISSING"],
             "transformation": "MISSING", "evidence_source": "historical_precedent"},
        ],
        {"DB.SRC.CONTACTS": {"columns": ["ID", "REGION_CODE"]}},
    )
    assert len(candidates) == 1
    assert candidates[0]["source_columns"] == ["DB.SRC.CONTACTS.REGION_CODE"]
    assert candidates[0]["confidence"] < 0.8
    assert "business applicability" in candidates[0]["reason"]


def test_historical_source_cte_overrides_stale_snapshot_driving_table():
    from app.agent_tools.workbench import _historical_sql_driving_source
    sql=('WITH SOURCE AS (SELECT c.ID FROM DB.SRC.CONTACTS c '
         'JOIN DB.SRC.ADDRESSES a ON c.ID=a.CONTACT_ID) SELECT ID FROM SOURCE')
    assert _historical_sql_driving_source(sql,['DB.SRC.ADDRESSES','DB.SRC.CONTACTS'])=='DB.SRC.CONTACTS'
    assert _historical_sql_driving_source(sql,['DB.SRC.ADDRESSES']) is None


def test_unused_historical_ctes_do_not_expand_active_source_graph():
    from app.agent_tools.workbench import _active_sql_lineage
    from app.core.sql_parser import parse_sql_document
    sql=(
        'WITH UnusedMaster AS (SELECT ID FROM DB.SRC.UNUSED), '
        'Billing AS (SELECT CONTACT_ID FROM DB.SRC.ADDRESSES), '
        'SOURCE AS (SELECT c.ID FROM DB.SRC.CONTACTS c '
        'LEFT JOIN Billing b ON b.CONTACT_ID=c.ID) '
        'SELECT s.ID FROM SOURCE s LEFT JOIN DB.SRC.COUNTRY_CODES cc ON cc.ID=s.ID'
    )
    references, active_ctes = _active_sql_lineage(sql,parse_sql_document(sql))
    assert set(references)=={
        'DB.SRC.CONTACTS','DB.SRC.ADDRESSES','DB.SRC.COUNTRY_CODES',
    }
    assert 'DB.SRC.UNUSED' not in references
    assert active_ctes == {'BILLING', 'SOURCE'}


def test_historical_join_evidence_preserves_scoped_column_pairs():
    from app.core.sql_parser import parse_sql_document
    sql = (
        'SELECT c.ID FROM DB.SRC.CONTACTS c '
        'LEFT JOIN DB.SRC.CONTACT_FAMILY_MEMBERS m '
        'ON m.CONTACT_ID = c.ID AND m.DELETED = FALSE'
    )
    joins = parse_sql_document(sql).join_patterns
    assert len(joins) == 1
    assert joins[0].column_pairs == [
        {'left_column': 'ID', 'right_column': 'CONTACT_ID'},
    ]
    ambiguous = parse_sql_document(
        'SELECT c.ID FROM DB.SRC.CONTACTS c JOIN DB.SRC.MEMBERS m '
        'ON m.CONTACT_ID = c.ID OR m.LEGACY_ID = c.ID'
    ).join_patterns
    assert ambiguous[0].column_pairs == []


def test_historical_join_aliases_are_local_to_each_cte_select():
    from app.core.sql_parser import parse_sql_document

    sql = (
        'WITH first AS (SELECT a.ID FROM DB.ONE.EVENTS a '
        'JOIN DB.ONE.CATEGORIES x ON x.ID = a.CATEGORY_ID), '
        'second AS (SELECT b.ID FROM DB.TWO.EVENTS b '
        'JOIN DB.TWO.REGION_LOOKUP x ON '
        'TRIM(UPPER(x.ALIAS)) = TRIM(UPPER(b.REGION)) OR '
        'TRIM(UPPER(x.CODE)) = TRIM(UPPER(b.REGION))) '
        'SELECT ID FROM second'
    )
    joins = parse_sql_document(sql).join_patterns
    lookup = next(item for item in joins if item.right_table == 'DB.TWO.REGION_LOOKUP')
    assert lookup.scope_aliases['X'] == 'DB.TWO.REGION_LOOKUP'
    assert lookup.scope_aliases['B'] == 'DB.TWO.EVENTS'
    assert lookup.column_pairs == []


def test_published_join_reuse_requires_current_contract_and_accepted_status():
    from unittest.mock import Mock
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._describe_table = Mock(side_effect=lambda name: {
        'columns': ['ID'] if name.endswith('CONTACTS') else ['CONTACT_ID'],
    })
    selected = ['DB.SRC.CONTACTS', 'DB.SRC.MEMBERS']
    join = {
        'left_table': 'DB.SRC.CONTACTS', 'right_table': 'DB.SRC.MEMBERS',
        'join_type': 'LEFT',
        'conditions': [{'left_column': 'ID', 'right_column': 'CONTACT_ID'}],
    }
    precedents = [
        {'sttm_id': 'draft', 'sttm_status': 'IN_PROGRESS', 'relationships': [join]},
        {'sttm_id': 'published', 'sttm_status': 'COMPLETE', 'relationships': [join]},
        {'sttm_id': 'stale', 'sttm_status': 'PUBLISHED', 'relationships': [
            {**join, 'conditions': [{'left_column': 'OLD_ID', 'right_column': 'CONTACT_ID'}]},
        ]},
    ]
    accepted = handler._published_relationship_evidence(precedents, selected)
    assert len(accepted) == 1
    assert accepted[0]['evidence_ref'] == 'sttm_precedent:published'
    assert accepted[0]['trust_state'] == 'published_current_columns_verified_cardinality_pending'


def test_published_sql_join_is_reusable_without_snapshot_join_when_current():
    from unittest.mock import Mock
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._describe_table = Mock(side_effect=lambda name: {
        'columns': ['ID'] if name.endswith('CONTACTS') else ['CONTACT_ID'],
    })
    accepted = handler._published_relationship_evidence([{
        'sttm_id': 'published', 'sttm_status': 'COMPLETE', 'relationships': [],
        'mapping_sql': 'SELECT c.ID FROM DB.SRC.CONTACTS c LEFT JOIN DB.SRC.MEMBERS m ON c.ID = m.CONTACT_ID',
    }], ['DB.SRC.CONTACTS', 'DB.SRC.MEMBERS'])
    assert len(accepted) == 1
    assert accepted[0]['conditions'] == [{
        'left_column': 'ID', 'right_column': 'CONTACT_ID', 'operator': '=',
    }]
    filtered = handler._published_relationship_evidence([{
        'sttm_id': 'published', 'sttm_status': 'COMPLETE', 'relationships': [],
        'mapping_sql': ('SELECT c.ID FROM DB.SRC.CONTACTS c LEFT JOIN DB.SRC.MEMBERS m '
                        'ON c.ID = m.CONTACT_ID AND m.DELETED = FALSE'),
    }], ['DB.SRC.CONTACTS', 'DB.SRC.MEMBERS'])
    assert filtered == []


def test_completed_precedent_scopes_joins_to_reachable_ctes_and_current_contract():
    from app.agent_tools.workbench import _scoped_precedent_query
    sql = (
        'WITH UNUSED AS (SELECT ID FROM DB.SRC.EXTRA), '
        'DEDUP AS (SELECT a.ID, b.LABEL FROM DB.SRC.ADDRESSES a '
        'LEFT JOIN DB.SRC.CODES b ON b.ID=a.CODE_ID '
        'QUALIFY ROW_NUMBER() OVER (PARTITION BY a.ID ORDER BY b.LABEL)=1) '
        'SELECT c.ID AS HOUSEHOLD_ID, d.LABEL AS COUNTRY '
        'FROM DB.SRC.CONTACTS c LEFT JOIN DEDUP d ON d.ID=c.ID'
    )
    scoped = _scoped_precedent_query(
        sql,
        allowed_sources=['DB.SRC.CONTACTS', 'DB.SRC.ADDRESSES', 'DB.SRC.CODES'],
        target_columns=['HOUSEHOLD_ID', 'COUNTRY'],
    )
    assert set(scoped['physical_sources']) == {
        'DB.SRC.CONTACTS', 'DB.SRC.ADDRESSES', 'DB.SRC.CODES',
    }
    assert scoped['active_ctes'] == ['DEDUP']


def test_small_identifier_source_does_not_establish_full_target_coverage():
    columns = ['KEY', *[f'ATTRIBUTE_{i}' for i in range(25)]]
    result = assess_source_readiness(columns, ['DB.SRC.KEY_MAP'],
        [{'target_column':'KEY','source_columns':['DB.SRC.KEY_MAP.KEY']}], [])
    assert not result['ready_for_analyst']
    assert len(result['unresolved_columns']) == 25


def test_historical_reference_prefers_a_verified_precedent_source():
    from app.agent_tools.source_readiness import resolve_visible_references
    visible = ['DB.CURRENT.CONTACTS', 'DB.ARCHIVE.CONTACTS']
    resolved, unresolved = resolve_visible_references(
        ['CONTACTS'], visible, ['DB.CURRENT.CONTACTS'],
    )
    assert resolved == ['DB.CURRENT.CONTACTS']
    assert unresolved == []
    assert resolve_visible_references(['CONTACTS'], visible) == ([], ['CONTACTS'])


def test_disconnected_sources_are_not_approvable_from_unrelated_joins():
    from app.agent_tools.source_readiness import disconnected_plan_sources
    relationships = [{
        'left_table': {'database': 'DB', 'schema': 'SRC', 'table': 'CONTACTS'},
        'right_table': {'database': 'DB', 'schema': 'SRC', 'table': 'STATUS'},
        'conditions': [{'left_column': 'STATUS_ID', 'right_column': 'ID'}],
    }, {
        'left_table': 'DB.SRC.ADDRESSES',
        'right_table': 'DB.SRC.COUNTRY_CODES',
        'conditions': [{'left_column': 'COUNTRY', 'right_column': 'CODE'}],
    }]
    assert disconnected_plan_sources('DB.SRC.CONTACTS', [
        'DB.SRC.STATUS', 'DB.SRC.ADDRESSES', 'DB.SRC.COUNTRY_CODES',
    ], relationships) == ['DB.SRC.ADDRESSES', 'DB.SRC.COUNTRY_CODES']


def test_multisource_lineage_must_be_visible_even_if_one_candidate_covers_target():
    rows = [{'target_column':'NAME','source_columns':['DB.SRC.PARTY.NAME']},
            {'target_column':'NAME','source_columns':['DB.SRC.HISTORY.NAME']}]
    result = assess_source_readiness(['NAME'], ['DB.SRC.PARTY'], rows, [])
    assert result['missing_source_tables'] == ['DB.SRC.HISTORY']
    assert not result['ready_for_analyst']


def test_constants_allow_different_column_counts_without_claiming_business_approval():
    rows = [{'target_column':'KEY','source_columns':['DB.SRC.KEY_MAP.KEY']},
            {'target_column':'FLAG','mapping_mode':'constant','constant_value':False}]
    result = assess_source_readiness(['KEY','FLAG'], ['DB.SRC.KEY_MAP'], rows, [])
    assert result['ready_for_analyst']
    assert not result['business_correctness_verified']


def test_command_ids_fit_existing_schema_and_preserve_legacy_idempotency():
    run_id = 'run_' + 'a'*32
    values = dict(command_id=f'{run_id}:project.create_draft:migration_run:{run_id}',
                  run_id=run_id, step_id='project.create_draft', operation='project.create_draft',
                  subject_key='migration_run:'+run_id, actor=AgentActor(app_user_id='user',effective_role='EDITOR'),
                  payload={'name':'generic project'})
    first = AgentCommand(**values)
    assert len(first.command_id) == 64
    assert AgentCommand(**values).command_id == first.command_id
    assert AgentCommand(**{**values,'command_id':'short-existing-id'}).command_id == 'short-existing-id'
    assert AgentCommand(**{**values,'command_id':'short-existing-id'}).idempotency_key == first.idempotency_key
    assert AgentCommand.model_validate(first.model_dump()).command_id == first.command_id


def test_historical_sql_recovers_missing_picker_sources_without_guessing_schema():
    from app.agent_tools.source_readiness import resolve_visible_references
    resolved, unresolved = resolve_visible_references(['SRC.PARTY','COUNTRY_CODES','MISSING'],
        ['DB.SRC.PARTY','DB.LOOKUP.COUNTRY_CODES','OTHER.LOOKUP.COUNTRY_CODES'])
    assert resolved == ['DB.SRC.PARTY']
    assert unresolved == ['COUNTRY_CODES','MISSING']


def test_legacy_graph_learning_is_structured_without_promoting_trust():
    from app.core.learning_normalization import normalize_legacy_learning
    record={'LEARNING_ID':'legacy-cte','LEARNING_TYPE':'cte_lineage','TRUST_STAGE':'evidence',
            'ATTRIBUTES':{'target_table':'DB.TGT.PARTY','source_tables':['DB.SRC.PARTY'],
                          'cte_sql':'SELECT KEY FROM DB.SRC.PARTY'},'CONFIDENCE':0.99}
    normalized=normalize_legacy_learning(record)
    assert normalized['subject_key'].startswith('cte_lineage:DB.TGT.PARTY:')
    assert normalized['trust_stage']=='evidence'
    assert normalized['structured_rule']['cte_sql']=='SELECT KEY FROM DB.SRC.PARTY'
    assert normalize_legacy_learning(record)==normalized
    assert 'SUBJECT_KEY' not in record


def test_evidence_preparation_discovers_precedents_and_sql_sources_without_model_project_ids():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.agent_runs.models import ToolResult
    handler=WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._domain_lock=threading.RLock()
    handler._learning=None
    handler._tool=Mock()
    handler._describe_table=Mock(return_value={'columns':['KEY','NAME'],'column_contracts':[]})
    handler._describe_tables=Mock(return_value={})
    snapshot={'source_tables':['DB.SRC.KEY_MAP'],
              'mapping_sql':('WITH BillingAddress AS (SELECT KEY FROM DB.SRC.PARTY), '
                             'FamilyHOH AS (SELECT p.KEY, p.NAME FROM DB.SRC.PARTY p '
                             'JOIN BillingAddress b ON p.KEY=b.KEY) '
                             'SELECT f.KEY, f.NAME FROM FamilyHOH f JOIN DB.SRC.KEY_MAP m ON f.KEY=m.KEY'),
              'derived_sources':[{'id':'sql-cte:BillingAddress','name':'BillingAddress'},
                                 {'id':'sql-cte:FamilyHOH','name':'FamilyHOH'}],
              'mapping_rows':[{'target_column':'KEY','source_columns':['DB.SRC.KEY_MAP.KEY']},
                              {'target_column':'NAME','source_columns':['DB.SRC.PARTY.NAME']}]}
    detail=SimpleNamespace(latest_snapshot=snapshot,sources=[],mapping_rows=[],
        sttm=SimpleNamespace(sttm_name='prior',target_table='DB.TGT.PARTY',coverage_percent=100))
    weak_detail=SimpleNamespace(latest_snapshot={
        'source_tables':['DB.SRC.SMALL_MAP'],
        'mapping_rows':[{'target_column':'KEY','source_columns':['DB.SRC.SMALL_MAP.KEY']}],
    },sources=[],mapping_rows=[],
        sttm=SimpleNamespace(sttm_name='incomplete mapper',target_table='DB.TGT.PARTY',coverage_percent=100))
    handler._projects=SimpleNamespace(find_target_precedent_projects=Mock(return_value=['project']),
                                     get_sttm_detail=Mock(side_effect=lambda sttm_id: (
                                         weak_detail if sttm_id == 'weak-sttm' else detail)))
    handler.get_project_context=Mock(return_value=ToolResult(status='succeeded',summary='Prior',data={
        'project':{'project_name':'Prior'},'mappings':[
            {'sttm_id':'weak-sttm','target_table':'DB.TGT.PARTY','coverage_percent':100},
            {'sttm_id':'prior-sttm','target_table':'DB.TGT.PARTY','coverage_percent':100},
        ]}))
    handler._session=Mock()
    handler._session.sql.return_value.collect.return_value=[
        {'TABLE_CATALOG':'DB','TABLE_SCHEMA':'SRC','TABLE_NAME':'KEY_MAP'},
        {'TABLE_CATALOG':'DB','TABLE_SCHEMA':'SRC','TABLE_NAME':'SMALL_MAP'},
        {'TABLE_CATALOG':'DB','TABLE_SCHEMA':'SRC','TABLE_NAME':'PARTY'}]
    handler.retrieve_fir_evidence=Mock(return_value=ToolResult(status='succeeded',summary='FIR',data={'cards':[]}))
    handler.read_stored_semantic_context=Mock(return_value=ToolResult(status='succeeded',summary='No registry',data={'status':'unavailable'}))
    handler.search_workbench_rag=Mock(return_value=ToolResult(status='succeeded',summary='No documents',data={'hits':[]}))
    handler.ask_sql_analyst=Mock()
    result=handler.prepare_migration_evidence({'run_id':'run','prompt':'Map party','authorized_schemas':['DB.SRC']},
        source_tables=['DB.SRC.KEY_MAP'],target_table='DB.TGT.PARTY')
    assert result.data['source_tables']==['DB.SRC.KEY_MAP']
    assert 'DB.SRC.PARTY' in result.data['historical_source_candidates']
    assert any(item['table'] == 'DB.SRC.PARTY' and item['target_column_lineage_count'] >= 1
               for item in result.data['source_candidate_evidence'])
    assert not result.data['source_readiness']['ready_for_analyst']
    assert result.data['exact_target_precedents'][0]['mapping_row_count']==2
    assert result.data['exact_target_precedents'][0]['sttm_id']=='prior-sttm'
    assert any(item['evidence_id'] == 'sttm_precedent:weak-sttm'
               and item['target_column'] == 'KEY'
               for item in result.data['plan_candidate']['auto_map']['mapping_evidence'])
    preparation=result.data['plan_candidate']['source_preparation']
    assert not any('derived source requires SQL recovery' in value.lower()
                   for value in preparation['unresolved_items'])
    assert preparation['derived_sources']==[]
    assert preparation['relationships']==[]
    assert not preparation['precedent_reference']
    assert result.data['historical_derived_candidates']
    handler._projects.find_target_precedent_projects.assert_called_once()
    handler.ask_sql_analyst.assert_not_called()  # Incomplete semantics cannot be bypassed by source coverage.

    unselected=handler.prepare_migration_evidence({'run_id':'run2','prompt':'Map party','authorized_schemas':['DB.SRC']},
        source_tables=[],target_table='DB.TGT.PARTY')
    assert unselected.data['source_tables']==[]
    assert unselected.data['historical_source_candidates']
    assert unselected.data['source_readiness']['missing_source_tables'] == []
    assert not unselected.data['source_readiness']['ready_for_analyst']
    assert unselected.data['plan_candidate']['source_preparation']['driving_source'] is None
    assert unselected.data['plan_candidate']['execution_steps'][0]['sql'] is None
    assert any('current driving source' in item.lower() for item in unselected.data['plan_candidate']['source_preparation']['unresolved_items'])


def test_named_driver_expands_exact_target_precedent_and_keeps_firm_value_unresolved():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.agent_runs.models import ToolResult

    sql = ("SET FirmId = 1101;\nWITH Billing AS (SELECT CONTACT_ID, CITY FROM DB.SRC.ADDRESSES), "
           "SOURCE AS (SELECT c.ID, b.CITY FROM DB.SRC.CONTACTS c "
           "LEFT JOIN Billing b ON c.ID=b.CONTACT_ID) "
           "SELECT s.ID AS HOUSEHOLD_ID, s.CITY AS BILLINGCITY, $FirmId AS FIRM_ID, "
           "'legacy' AS SOURCE_FLAG, '001-legacy-firm' AS TRANSACTION_FIRM__C FROM SOURCE s")
    snapshot = {
        'source_tables': ['DB.SRC.CONTACTS', 'DB.SRC.ADDRESSES'],
        'mapping_sql': sql,
        'mapping_rows': [
            {'target_column': 'HOUSEHOLD_ID', 'source_columns': ['DB.SRC.CONTACTS.ID']},
            {'target_column': 'BILLINGCITY', 'source_columns': ['DB.SRC.ADDRESSES.CITY']},
            {'target_column': 'FIRM_ID', 'mapping_mode': 'constant', 'constant_value': '$FirmId'},
            {'target_column': 'SOURCE_FLAG', 'mapping_mode': 'constant', 'constant_value': 'legacy'},
            {'target_column': 'TRANSACTION_FIRM__C', 'mapping_mode': 'constant',
             'constant_value': '001-legacy-firm'},
        ],
    }
    detail = SimpleNamespace(latest_snapshot=snapshot, sources=[], mapping_rows=[],
        sttm=SimpleNamespace(sttm_name='prior', target_table='DB.TGT.HOUSEHOLD',
                             coverage_percent=100, status='COMPLETE', project_id='old-project'))
    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._domain_lock = threading.RLock()
    handler._learning = None
    handler._tool = Mock()
    handler._describe_tables = Mock(return_value={})
    handler._describe_table = Mock(side_effect=lambda table: {
        'columns': ['HOUSEHOLD_ID', 'BILLINGCITY', 'FIRM_ID', 'SOURCE_FLAG', 'TRANSACTION_FIRM__C']
                   if table == 'DB.TGT.HOUSEHOLD'
                   else ['ID', 'CONTACT_ID', 'CITY'],
        'column_contracts': [],
    })
    handler._projects = SimpleNamespace(
        find_target_precedent_projects=Mock(return_value=['old-project']),
        get_sttm_detail=Mock(return_value=detail),
    )
    handler.get_project_context = Mock(return_value=ToolResult(status='succeeded', summary='Prior', data={
        'project': {'project_name': 'Prior'},
        'mappings': [{'sttm_id': 'prior-sttm', 'target_table': 'DB.TGT.HOUSEHOLD',
                      'status': 'COMPLETE', 'coverage_percent': 100}],
    }))
    handler._session = Mock()
    handler._session.sql.return_value.collect.return_value = [
        {'TABLE_CATALOG': 'DB', 'TABLE_SCHEMA': 'SRC', 'TABLE_NAME': name}
        for name in ('CONTACTS', 'ADDRESSES')
    ]
    join = {'left_table': 'DB.SRC.CONTACTS', 'right_table': 'DB.SRC.ADDRESSES',
            'join_type': 'LEFT', 'conditions': [{'left_column': 'ID', 'right_column': 'CONTACT_ID'}],
            'source': 'SEMANTIC_REGISTRY'}
    handler.retrieve_fir_evidence = Mock(return_value=ToolResult(status='succeeded', summary='FIR', data={'cards': []}))
    handler.discover_current_relationships = Mock(return_value=ToolResult(status='succeeded', summary='Joins',
        data={'active': [join], 'recommendations': []}))
    handler.read_stored_semantic_context = Mock(return_value=ToolResult(status='succeeded', summary='Semantic',
        data={'status': 'available', 'analyst_ready': True, 'verified_relationships': [join]}))
    handler.search_workbench_rag = Mock(return_value=ToolResult(status='succeeded', summary='RAG', data={'hits': []}))
    handler.ask_sql_analyst = Mock(return_value=ToolResult(status='failed', summary='No SQL'))

    result = handler.prepare_migration_evidence(
        {'run_id': 'run', 'prompt': 'Map household using CONTACTS', 'authorized_schemas': ['DB.SRC']},
        source_tables=['DB.SRC.CONTACTS'], target_table='DB.TGT.HOUSEHOLD',
    )
    source = result.data['plan_candidate']['source_preparation']
    assert source['driving_source'] == 'DB.SRC.CONTACTS'
    assert source['supporting_sources'] == ['DB.SRC.ADDRESSES']
    assert source['relationships']
    assert any(item['source'] == 'HISTORICAL_CTE_KEY_CANDIDATE'
               and item['left_table']['table'] == 'CONTACTS'
               and item['right_table']['table'] == 'ADDRESSES'
               for item in result.data['historical_relationship_candidates'])
    assert {item['name'] for item in source['derived_sources']} >= {'Billing', 'SOURCE'}
    assert source['source_rationale']['DB.SRC.ADDRESSES']
    binding = next(item for item in source['value_bindings'] if item['name'] == 'FirmId')
    assert binding['candidate_value'] == '1101'

    assert binding['resolved_value'] is None
    assert binding['target_columns'] == ['FIRM_ID']
    assert all(item['name'] != 'constant_SOURCE_FLAG' for item in source['value_bindings'])
    transaction_firm = next(item for item in source['value_bindings']
                            if item['name'] == 'TransactionFirmID')
    assert transaction_firm['target_columns'] == ['TRANSACTION_FIRM__C']
    assert all(item['name'] != 'constant_TRANSACTION_FIRM__C' for item in source['value_bindings'])
    assert any(item['subject'] == 'value_binding' for item in result.data['plan_candidate']['decisions'])
    handler._projects.list_project_attributes = Mock(return_value=[
        SimpleNamespace(attribute_name='FirmId', attribute_value='2202', attribute_type='INT'),
        SimpleNamespace(attribute_name='constant_SOURCE_FLAG', attribute_value='current', attribute_type='VARCHAR'),
        SimpleNamespace(attribute_name='TransactionFirmID', attribute_value='001-current-firm',
                        attribute_type='VARCHAR'),
    ])
    applicable = handler.prepare_migration_evidence(
        {'run_id': 'run-current', 'project_id': 'current-project',
         'prompt': 'Map household using CONTACTS', 'authorized_schemas': ['DB.SRC']},
        source_tables=['DB.SRC.CONTACTS'], target_table='DB.TGT.HOUSEHOLD',
    )
    current_source = applicable.data['plan_candidate']['source_preparation']
    assert {item['resolved_value'] for item in current_source['value_bindings']} == {
        '2202', 'current', '001-current-firm'}
    assert all(item['subject'] != 'value_binding' for item in applicable.data['plan_candidate']['decisions'])
    different_grain = handler.prepare_migration_evidence(
        {'run_id': 'run-addresses', 'prompt': 'Map household using ADDRESSES',
         'authorized_schemas': ['DB.SRC']},
        source_tables=['DB.SRC.ADDRESSES'], target_table='DB.TGT.HOUSEHOLD',
    )
    different_source = different_grain.data['plan_candidate']['source_preparation']
    assert different_source['driving_source'] == 'DB.SRC.ADDRESSES'
    assert different_source['precedent_reference'] == {}
    assert 'DB.SRC.CONTACTS' not in different_source['supporting_sources']
    handler.retrieve_fir_evidence = Mock(return_value=ToolResult(status='succeeded', summary='FIR', data={
        'cards': [{'learning_id': 'accepted-lineage', 'target_column': 'SOURCE_FLAG',
                   'approval_state': 'approved',
                   'source_columns': ['DB.SRC.CONTACTS.ID']}],
    }))
    fir_expanded = handler.prepare_migration_evidence(
        {'run_id': 'run-fir', 'prompt': 'Map household using ADDRESSES',
         'authorized_schemas': ['DB.SRC']},
        source_tables=['DB.SRC.ADDRESSES'], target_table='DB.TGT.HOUSEHOLD',
    ).data['plan_candidate']['source_preparation']
    assert fir_expanded['driving_source'] == 'DB.SRC.ADDRESSES'
    assert fir_expanded['supporting_sources'] == ['DB.SRC.CONTACTS']
    assert 'accepted-lineage' in fir_expanded['source_rationale']['DB.SRC.CONTACTS']
    handler.retrieve_fir_evidence = Mock(return_value=ToolResult(status='succeeded', summary='FIR', data={
        'cards': [
            {'learning_id': 'accepted-lineage', 'target_column': 'SOURCE_FLAG',
             'approval_state': 'approved', 'source_columns': ['DB.SRC.CONTACTS.ID']},
            {'learning_id': 'competing-lineage', 'target_column': 'SOURCE_FLAG',
             'approval_state': 'approved', 'source_columns': ['DB.SRC.ADDRESSES.ID']},
        ],
    }))
    ambiguous_fir = handler.prepare_migration_evidence(
        {'run_id': 'run-fir-conflict', 'prompt': 'Map household using ADDRESSES',
         'authorized_schemas': ['DB.SRC']},
        source_tables=['DB.SRC.ADDRESSES'], target_table='DB.TGT.HOUSEHOLD',
    ).data['plan_candidate']['source_preparation']
    assert 'DB.SRC.CONTACTS' not in ambiguous_fir['supporting_sources']
    handler.retrieve_fir_evidence = Mock(return_value=ToolResult(status='succeeded', summary='FIR', data={'cards': []}))
    alternate_join = {**join, 'conditions': [{'left_column': 'ID', 'right_column': 'CITY'}],
                      'source': 'PUBLISHED_PRECEDENT'}
    handler.read_stored_semantic_context = Mock(return_value=ToolResult(status='succeeded', summary='Semantic',
        data={'status': 'available', 'analyst_ready': True, 'verified_relationships': [alternate_join]}))
    conflicted = handler.prepare_migration_evidence(
        {'run_id': 'run-conflict', 'project_id': 'current-project',
         'prompt': 'Map household using CONTACTS', 'authorized_schemas': ['DB.SRC']},
        source_tables=['DB.SRC.CONTACTS'], target_table='DB.TGT.HOUSEHOLD',
    )
    join_decision = next(item for item in conflicted.data['plan_candidate']['decisions']
                         if item['subject'] == 'join')
    assert len(join_decision['alternatives']) == 1
    assert join_decision['alternatives'][0]['relationship']['conditions'][0]['right_column'] == 'CONTACT_ID'
    assert not any('disagree on join keys' in item
                   for item in conflicted.data['plan_candidate']['source_preparation']['unresolved_items'])
    handler._describe_table = Mock(side_effect=lambda table: {
        'columns': ['HOUSEHOLD_ID', 'BILLINGCITY', 'FIRM_ID', 'SOURCE_FLAG', 'TRANSACTION_FIRM__C']
                   if table == 'DB.TGT.HOUSEHOLD'
                   else ['ID', 'CONTACT_ID'] if table == 'DB.SRC.ADDRESSES'
                   else ['ID', 'CONTACT_ID', 'CITY'],
        'column_contracts': [],
    })
    stale = handler.prepare_migration_evidence(
        {'run_id': 'run-stale', 'prompt': 'Map household using CONTACTS', 'authorized_schemas': ['DB.SRC']},
        source_tables=['DB.SRC.CONTACTS'], target_table='DB.TGT.HOUSEHOLD',
    )
    assert any('DB.SRC.ADDRESSES.CITY' in item
               for item in stale.data['plan_candidate']['source_preparation']['unresolved_items'])


def test_precedent_lookup_join_candidates_follow_cte_lineage_without_named_tables():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.agent_runs.models import ToolResult
    from app.agent_tools.join_research import research_questions

    event, location, lookup, user_map = ('DB.SRC.EVENTS', 'DB.SRC.LOCATIONS',
                                         'DB.SRC.REGION_LOOKUP', 'DB.SRC.USER_MAP')
    sql = (
        'WITH users AS (SELECT * FROM DB.SRC.USER_MAP), '
        "prepared AS (SELECT e.ID, l.REGION, 'No' AS STATUS_FLAG FROM DB.SRC.EVENTS e "
        'LEFT JOIN DB.SRC.LOCATIONS l ON e.LOCATION_ID = l.ID '
        'LEFT JOIN users u ON u.ID = e.OWNER_ID) '
        'SELECT p.ID AS EVENT_ID, r.LABEL AS REGION_LABEL, p.STATUS_FLAG AS EVENT_FLAG FROM prepared p '
        'LEFT JOIN DB.SRC.REGION_LOOKUP r ON '
        'TRIM(UPPER(p.REGION)) = TRIM(UPPER(r.ALIAS)) OR '
        'TRIM(UPPER(p.REGION)) = TRIM(UPPER(r.CODE))'
    )
    snapshot = {'source_tables': [event, location, lookup, user_map], 'mapping_sql': sql,
                'mapping_rows': [{'target_column': 'EVENT_ID', 'source_columns': [f'{event}.ID']},
                                 {'target_column': 'REGION_LABEL', 'source_columns': [f'{lookup}.LABEL']},
                                 {'target_column': 'EVENT_FLAG', 'source_columns': ['prepared.STATUS_FLAG']}]}
    detail = SimpleNamespace(latest_snapshot=snapshot, sources=[], mapping_rows=[],
        sttm=SimpleNamespace(sttm_name='prior', target_table='DB.TGT.EVENT_RESULT',
                             coverage_percent=100, status='COMPLETE', project_id='old-project'))
    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._domain_lock = threading.RLock()
    handler._learning = None
    handler._tool = Mock()
    handler._describe_tables = Mock(return_value={})
    handler._describe_table = Mock(side_effect=lambda table: {
        'columns': ['EVENT_ID', 'REGION_LABEL', 'EVENT_FLAG'] if table == 'DB.TGT.EVENT_RESULT'
                   else ['ID', 'LOCATION_ID', 'OWNER_ID'] if table == event
                   else ['ID', 'REGION'] if table == location
                   else ['ID'] if table == user_map
                   else ['CODE', 'ALIAS', 'LABEL'],
        'column_contracts': [],
    })
    handler._projects = SimpleNamespace(
        find_target_precedent_projects=Mock(return_value=['old-project']),
        get_sttm_detail=Mock(return_value=detail),
    )
    handler.get_project_context = Mock(return_value=ToolResult(status='succeeded', summary='Prior', data={
        'project': {'project_name': 'Prior'},
        'mappings': [{'sttm_id': 'prior-sttm', 'target_table': 'DB.TGT.EVENT_RESULT',
                      'status': 'COMPLETE', 'coverage_percent': 100}],
    }))
    handler._session = Mock()
    handler._session.sql.return_value.collect.return_value = [
        {'TABLE_CATALOG': 'DB', 'TABLE_SCHEMA': 'SRC', 'TABLE_NAME': name}
        for name in ('EVENTS', 'LOCATIONS', 'REGION_LOOKUP', 'USER_MAP')
    ]
    handler.retrieve_fir_evidence = Mock(return_value=ToolResult(status='succeeded', summary='FIR', data={'cards': []}))
    handler.discover_current_relationships = Mock(return_value=ToolResult(status='succeeded', summary='Joins',
        data={'active': [], 'recommendations': []}))
    handler.read_stored_semantic_context = Mock(return_value=ToolResult(status='succeeded', summary='Semantic',
        data={'status': 'unavailable', 'analyst_ready': False, 'verified_relationships': []}))
    handler.search_workbench_rag = Mock(return_value=ToolResult(status='succeeded', summary='RAG', data={'hits': []}))
    handler.ask_sql_analyst = Mock(return_value=ToolResult(status='failed', summary='No SQL'))

    result = handler.prepare_migration_evidence(
        {'run_id': 'run', 'prompt': 'Map events using EVENTS', 'authorized_schemas': ['DB.SRC']},
        source_tables=[event], target_table='DB.TGT.EVENT_RESULT',
    )
    candidates = result.data['historical_relationship_candidates']
    flag = next(item for item in result.data['plan_candidate']['auto_map']['mapping_evidence']
                if item['target_column'] == 'EVENT_FLAG')
    assert flag['source_columns'] == []
    assert flag['mapping_mode'] == 'constant'
    assert flag['constant_value'] == 'No'
    assert all(binding['name'] != 'constant_EVENT_FLAG'
               for binding in result.data['plan_candidate']['source_preparation']['value_bindings'])
    lookup_join = next((item for item in candidates if item.get('normalized_lookup_alternative') == 'CODE'), None)
    assert lookup_join is not None, (candidates, result.data['plan_candidate']['source_preparation']['supporting_sources'],
                                     result.data['plan_candidate']['source_preparation']['precedent_reference'])
    assert lookup_join['left_table']['table'] == 'LOCATIONS'
    assert lookup_join['right_table']['table'] == 'REGION_LOOKUP'
    assert lookup_join['conditions'][0]['left_column'] == 'REGION'
    assert any(item['left_table']['table'] == 'EVENTS' and item['right_table']['table'] == 'LOCATIONS'
               for item in candidates)
    assert any(item['left_table']['table'] == 'EVENTS' and item['right_table']['table'] == 'USER_MAP'
               for item in candidates)
    questions = research_questions(result.model_dump(mode='json'))
    assert any(question['target'] == lookup and question['options'] for question in questions)


def test_verified_semantic_graph_reaches_plan_and_analyst_before_column_mapping():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.agent_runs.models import ToolResult

    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._domain_lock = threading.RLock()
    handler._learning = None
    handler._tool = Mock()
    handler._settings = SimpleNamespace(migration_agent_precedent_project_limit=5)
    handler._describe_table = Mock(return_value={'columns':['ID','NAME'], 'column_contracts':[]})
    handler._describe_tables = Mock(return_value={})
    handler._projects = SimpleNamespace(find_target_precedent_projects=Mock(return_value=[]))
    handler._session = Mock()
    handler._session.sql.return_value.collect.return_value = [
        {'TABLE_CATALOG':'DB','TABLE_SCHEMA':'SRC','TABLE_NAME':'FAMILIES'},
        {'TABLE_CATALOG':'DB','TABLE_SCHEMA':'SRC','TABLE_NAME':'CONTACTS'},
    ]
    join = {
        'left_table': {'database':'DB','schema':'SRC','table':'FAMILIES'},
        'right_table': {'database':'DB','schema':'SRC','table':'CONTACTS'},
        'conditions': [{'left_column':'ID','right_column':'FAMILY_ID','operator':'='}],
        'source': 'SEMANTIC_REGISTRY',
    }
    handler.retrieve_fir_evidence = Mock(return_value=ToolResult(status='succeeded', summary='FIR', data={'cards':[]}))
    handler.read_stored_semantic_context = Mock(return_value=ToolResult(status='succeeded', summary='Stored', data={
        'status':'available', 'analyst_ready':True, 'verified_relationships':[join],
    }))
    handler.discover_current_relationships = Mock(return_value=ToolResult(status='succeeded', summary='Current joins',
        data={'active':[join], 'recommendations':[]}))
    handler.search_workbench_rag = Mock(return_value=ToolResult(status='succeeded', summary='RAG', data={'hits':[]}))
    handler.ask_sql_analyst = Mock(return_value=ToolResult(status='succeeded', summary='Draft SQL', data={
        'sql':'SELECT f.ID, c.NAME FROM DB.SRC.FAMILIES f JOIN DB.SRC.CONTACTS c ON f.ID = c.FAMILY_ID',
    }))

    result = handler.prepare_migration_evidence({'run_id':'run', 'prompt':'Map household'},
        source_tables=['DB.SRC.FAMILIES','DB.SRC.CONTACTS'], target_table='DB.TGT.HOUSEHOLD')
    source = result.data['plan_candidate']['source_preparation']
    assert source['relationships'] == [join]
    assert source['unresolved_items'] == []
    assert result.data['source_readiness']['unresolved_columns'] == ['ID','NAME']
    assert result.data['analyst_eligibility']['eligible'] is True
    handler.ask_sql_analyst.assert_called_once()


def test_semantic_reader_excludes_unsafe_registry_join_from_verified_plan_evidence():
    from types import SimpleNamespace
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.schema.semantic_context import SemanticBundleStatus

    safe = {
        'left_table': {'database':'DB','schema':'SRC','table':'FAMILIES'},
        'right_table': {'database':'DB','schema':'SRC','table':'CONTACTS'},
        'conditions':[{'left_column':'ID','right_column':'FAMILY_ID'}],
        'source':'SEMANTIC_REGISTRY',
    }
    unsafe = {
        'left_table': {'database':'DB','schema':'SRC','table':'CONTACTS'},
        'right_table': {'database':'DB','schema':'SRC','table':'ADDRESSES'},
        'conditions':[{'left_column':'ID','right_column':'CONTACT_ID'}],
        'source':'SEMANTIC_REGISTRY',
    }
    class Semantic:
        def refresh_bundle(self, _request, **_kwargs):
            return SimpleNamespace(bundle_id='bundle',bundle_hash='hash', semantic_view_name=None,
                status=SemanticBundleStatus.READY,
                summary=SimpleNamespace(source_table_count=3, relationship_count=2,
                    composed_model_hash='model', tables=[]),
                semantic_context=[], reading_instructions=None, warnings=[], analyst_ready=False,
                excluded_relationships=[{'relationship':unsafe,'reason':'uniqueness unproven'}])
        def get_projection(self, _request):
            return SimpleNamespace(payload={'relationships':[safe,unsafe]},projection_id='projection',projection_hash='hash')
    handler = WorkbenchWorkflowHandlers(repository=object(),project_service=object(),session=object(),
        semantic_context=Semantic())
    result = handler.read_stored_semantic_context({'run_id':'run','app_user_id':'user','effective_role':'EDITOR'},
        source_tables=['DB.SRC.FAMILIES','DB.SRC.CONTACTS','DB.SRC.ADDRESSES'], target_table='DB.TGT.HOUSEHOLD')
    assert result.data['verified_relationships'] == [safe]
    assert result.data['excluded_relationship_count'] == 1


def test_current_relationship_discovery_reuses_active_service_and_checks_columns(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.schema.common import TableRef
    from app.schema.table_selection import RelationshipItem, RelationshipColumnMapping
    import app.core.table_selection as table_selection

    left = TableRef(database='DB', schema='SRC', table='FAMILIES')
    right = TableRef(database='DB', schema='SRC', table='CONTACTS')
    active = RelationshipItem(id='active', left_table=left, right_table=right,
        conditions=[RelationshipColumnMapping(left_column='ID', right_column='FAMILY_ID')],
        source='SEMANTIC_VIEW', review_required=False)
    reviewed = RelationshipItem(id='review', left_table=left, right_table=right,
        conditions=[RelationshipColumnMapping(left_column='ALT_ID', right_column='FAMILY_ID')],
        source='SEMANTIC_VIEW', review_required=True, review_reason='ambiguous key')
    service = Mock()
    service.list_relationship_discovery_for_tables.return_value = ([active], [active, reviewed])
    monkeypatch.setattr(table_selection, 'TableSelectionService', lambda *_args, **_kwargs: service)
    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._settings = SimpleNamespace(migration_agent_contract_batch_limit=8)
    handler._session = object()
    handler._domain_lock = threading.RLock()
    handler._tool = Mock()
    handler._describe_table = Mock(side_effect=lambda table: {
        'columns':['ID'] if table.endswith('FAMILIES') else ['FAMILY_ID'],
    })
    result = handler.discover_current_relationships({'run_id':'run', 'app_user_id':'user'},
        ['DB.SRC.FAMILIES','DB.SRC.CONTACTS'])
    assert result.status == 'succeeded'
    assert [item['id'] for item in result.data['active']] == ['active']
    assert result.data['active'][0]['trust_state'] == 'current_columns_verified_cardinality_pending'
    assert [item['id'] for item in result.data['recommendations']] == ['review']
    assert result.data['still_disconnected'] == []


def test_disconnected_sources_surface_scoped_semantic_bridge_candidates(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.core.semantic_knowledge_resolver import SemanticKnowledgeResolver
    import app.core.table_selection as table_selection

    service = Mock()
    service.list_relationship_discovery_for_tables.return_value = ([], [])
    monkeypatch.setattr(table_selection, 'TableSelectionService', lambda *_args, **_kwargs: service)
    monkeypatch.setattr(SemanticKnowledgeResolver, '__init__', lambda *_args: None)
    monkeypatch.setattr(SemanticKnowledgeResolver, 'resolve', lambda *_args: [{
        'fqn': 'DB.SRC.CONTACTS',
        'curated_version': None,
        'relationships': [
            {'related_table': 'DB.SRC.CONTACT_FAMILY_MEMBERS',
             'column_mappings': [{'fk_column': 'CONTACT_ID', 'pk_column': 'ID'}],
             'confidence': 'MEDIUM'},
            {'related_table': 'DB.PRIVATE.SECRET',
             'column_mappings': [{'fk_column': 'ID', 'pk_column': 'CONTACT_ID'}],
             'confidence': 'HIGH'},
        ],
    }])
    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._settings = SimpleNamespace(migration_agent_contract_batch_limit=8)
    handler._session = object()
    handler._domain_lock = threading.RLock()
    handler._tool = Mock()
    handler._describe_table = Mock(side_effect=lambda table: {
        'columns': ['ID'] if table == 'DB.SRC.CONTACTS'
        else ['CONTACT_ID', 'FAMILY_ID'] if table.endswith('CONTACT_FAMILY_MEMBERS')
        else [],
    })
    result = handler.discover_current_relationships(
        {'app_user_id': 'user', 'authorized_schemas': ['DB.SRC']},
        ['DB.SRC.CONTACTS', 'DB.SRC.CONTACT_FAMILIES'],
        visible_tables=['DB.SRC.CONTACTS', 'DB.SRC.CONTACT_FAMILIES',
                        'DB.SRC.CONTACT_FAMILY_MEMBERS', 'DB.PRIVATE.SECRET'],
    )
    assert result.status == 'succeeded'
    assert result.data['active'] == []
    assert result.data['still_disconnected']
    assert [item['related_table'] for item in result.data['expansion_candidates']] == [
        'DB.SRC.CONTACT_FAMILY_MEMBERS',
    ]
    assert result.data['expansion_candidates'][0]['active'] is False
    assert result.data['expansion_candidates'][0]['column_contract_status'] == 'reversed_candidate'
    assert result.data['expansion_candidates'][0]['candidate_conditions'] == [
        {'from_column': 'ID', 'related_column': 'CONTACT_ID'},
    ]


def test_schema_overflow_does_not_offer_an_unchanged_resume():
    from types import SimpleNamespace
    from app.agent_runs.recovery import failure_code,can_resume
    from app.agent_runs.models import RunStatus
    error=RuntimeError("String value is too long and would be truncated")
    assert failure_code(error)=='schema_contract_error'
    legacy=SimpleNamespace(error_code='1304',safe_error=str(error),status=RunStatus.FAILED,
                           resume_attempt=0,cancel_requested_at=None)
    assert not can_resume(legacy)
    legacy.error_code='budget_exhausted'
    legacy.safe_error='Budget exhausted'
    assert can_resume(legacy)
def test_join_research_offers_indirect_candidate_path_and_checks_explicit_rules() -> None:
    from app.agent_tools.join_research import parse_join_rules, research_questions

    driver = "DB.SRC.CONTACTS"
    bridge = "DB.SRC.FAMILIES"
    target = "DB.SRC.ADDRESSES"
    candidate = {
        "data": {
            "plan_candidate": {"source_preparation": {
                "driving_source": driver, "supporting_sources": [bridge, target], "relationships": [],
                "derived_sources": [{"name": "BillingAddress", "base_source_tables": [target]}],
            }},
            "historical_relationship_candidates": [
                {"left_table": driver, "right_table": bridge,
                 "conditions": [{"left_column": "FAMILY_ID", "right_column": "ID"}]},
                {"left_table": bridge, "right_table": target,
                 "conditions": [{"left_column": "ID", "right_column": "FAMILY_ID"}]},
            ],
        },
    }
    questions = research_questions(candidate)
    address = next(item for item in questions if item["target"] == target)
    assert len(address["options"][0]["joins"]) == 2
    assert address["cte_leads"] == ["BillingAddress"]
    parsed = parse_join_rules("CONTACTS.FAMILY_ID = FAMILIES.ID; FAMILIES.ID = ADDRESSES.FAMILY_ID",
                              [driver, bridge, target])
    assert len(parsed) == 2
    assert parsed[1]["right_table"] == target


def test_join_rules_tolerate_the_same_table_listed_more_than_once() -> None:
    from app.agent_tools.join_research import parse_join_rules

    # The clarify step merges driver, target, authorized scope and catalog
    # candidates; the same FQN routinely appears in several of those lists and
    # must not look like two different tables sharing a leaf name.
    selected = ["DB.SRC.CONTACTS", "db.src.contacts", "DB.SRC.CONTACT_FAMILIES",
                "DB.SRC.CONTACT_FAMILY_MEMBERS", "DB.SRC.CONTACTS"]
    parsed = parse_join_rules(
        "CONTACT_FAMILIES.ID = CONTACT_FAMILY_MEMBERS.FAMILY_ID; "
        "CONTACT_FAMILY_MEMBERS.CONTACT_ID = CONTACTS.ID",
        selected,
    )
    assert [(item["left_table"], item["right_table"]) for item in parsed] == [
        ("DB.SRC.CONTACT_FAMILIES", "DB.SRC.CONTACT_FAMILY_MEMBERS"),
        ("DB.SRC.CONTACT_FAMILY_MEMBERS", "DB.SRC.CONTACTS"),
    ]


def test_join_rules_still_reject_a_leaf_name_shared_by_two_schemas() -> None:
    from app.agent_tools.join_research import parse_join_rules

    with pytest.raises(ValueError, match="unambiguous"):
        parse_join_rules("CONTACTS.ID = NOTES.CONTACT_ID",
                         ["DB.SRC_A.CONTACTS", "DB.SRC_B.CONTACTS", "DB.SRC_A.NOTES"])
    qualified = parse_join_rules("DB.SRC_B.CONTACTS.ID = NOTES.CONTACT_ID",
                                 ["DB.SRC_A.CONTACTS", "DB.SRC_B.CONTACTS", "DB.SRC_A.NOTES"])
    assert qualified[0]["left_table"] == "DB.SRC_B.CONTACTS"


def test_join_research_can_offer_catalog_bridge_outside_initial_selection() -> None:
    from app.agent_tools.join_research import research_questions

    driver, bridge, target = "DB.SRC.CONTACTS", "DB.SRC.FAMILIES", "DB.SRC.ADDRESSES"
    prepared = {"data": {
        "plan_candidate": {"source_preparation": {"driving_source": driver,
                                                  "supporting_sources": [target], "relationships": []}},
        "catalog_candidates": [driver, bridge, target],
        "historical_relationship_candidates": [{"left_table": bridge, "right_table": target,
            "conditions": [{"left_column": "ID", "right_column": "FAMILY_ID"}]}],
        "current_relationships": {"expansion_candidates": [{
            "from_table": driver, "related_table": bridge, "column_contract_status": "verified",
            "candidate_conditions": [{"from_column": "FAMILY_ID", "related_column": "ID"}],
        }]},
    }}
    questions = research_questions(prepared)
    assert [item["target"] for item in questions] == [target]
    assert len(questions[0]["options"][0]["joins"]) == 2


def test_join_research_offers_unverified_current_column_candidates_when_catalog_has_no_path() -> None:
    from app.agent_tools.join_research import research_questions

    driver, target = "DB.SRC.CONTACTS", "DB.SRC.FAMILIES"
    prepared = {"data": {"plan_candidate": {"source_preparation": {
        "driving_source": driver, "supporting_sources": [target], "relationships": [],
    }}, "catalog_candidates": [driver, target]}}
    contracts = {driver: {"columns": ["ID", "FAMILY_ID"]}, target: {"columns": ["ID", "NAME"]}}
    question = research_questions(prepared, contracts)[0]
    assert question["options"]
    assert "Low confidence" in question["options"][0]["description"]
    assert question["options"][0]["joins"][0]["source"] == "CURRENT_COLUMN_NAME_PROPOSAL"


def test_join_research_excludes_stale_historical_columns_and_keeps_current_alternatives() -> None:
    from app.agent_tools.join_research import research_questions

    driver, target = "DB.SRC.CONTACTS", "DB.SRC.MEMBERS"
    prepared = {"data": {"plan_candidate": {"source_preparation": {
        "driving_source": driver, "supporting_sources": [target], "relationships": [],
    }}, "catalog_candidates": [driver, target], "historical_relationship_candidates": [
        {"left_table": driver, "right_table": target,
         "conditions": [{"left_column": "CONTACT_ID", "right_column": "ID"}]},
        {"left_table": driver, "right_table": target,
         "conditions": [{"left_column": "ID", "right_column": "CONTACT_ID"}]},
    ]}}
    contracts = {driver: {"columns": ["ID"]}, target: {"columns": ["ID", "CONTACT_ID"]}}
    options = research_questions(prepared, contracts)[0]["options"]
    assert options
    assert all(join["conditions"][0]["left_column"] != "CONTACT_ID"
               for option in options for join in option["joins"])
    assert any(join["conditions"][0] == {"left_column": "ID", "right_column": "CONTACT_ID", "operator": "="}
               for option in options for join in option["joins"])


def test_join_research_excludes_incompatible_current_key_types() -> None:
    from app.agent_tools.join_research import research_questions

    driver, target = "DB.SRC.CONTACTS", "DB.SRC.FAMILIES"
    prepared = {"data": {"plan_candidate": {"source_preparation": {
        "driving_source": driver, "supporting_sources": [target], "relationships": [],
    }}, "catalog_candidates": [driver, target], "historical_relationship_candidates": [
        {"left_table": driver, "right_table": target,
         "conditions": [{"left_column": "ID", "right_column": "TEXT_ID"}]},
        {"left_table": driver, "right_table": target,
         "conditions": [{"left_column": "ID", "right_column": "CONTACT_ID"}]},
    ]}}
    contracts = {
        driver: {"columns": ["ID"], "column_contracts": [{"name": "ID", "type": "NUMBER"}]},
        target: {"columns": ["TEXT_ID", "CONTACT_ID"], "column_contracts": [
            {"name": "TEXT_ID", "type": "VARCHAR"}, {"name": "CONTACT_ID", "type": "NUMBER"},
        ]},
    }
    options = research_questions(prepared, contracts)[0]["options"]
    assert options
    assert all(join["conditions"][0]["right_column"] != "TEXT_ID"
               for option in options for join in option["joins"])
    assert any(join["conditions"][0]["right_column"] == "CONTACT_ID"
               for option in options for join in option["joins"])


def test_join_research_offers_normalized_code_or_alias_and_parses_reviewed_rule() -> None:
    from app.agent_tools.join_research import parse_join_rules, research_questions

    driver, target = "DB.SRC.EVENTS", "DB.SRC.REGION_LOOKUP"
    prepared = {"data": {"plan_candidate": {"source_preparation": {
        "driving_source": driver, "supporting_sources": [target], "relationships": [],
    }}, "catalog_candidates": [driver, target], "historical_relationship_candidates": [{
        "left_table": driver, "right_table": target,
        "conditions": [{"left_column": "REGION_VALUE", "right_column": "REGION_CODE"}],
        "normalized_lookup_alternative": "REGION_ALIAS", "source": "HISTORICAL_NORMALIZED_LOOKUP_CANDIDATE",
    }]}}
    question = research_questions(prepared)[0]
    option = next(value for value in question["options"] if "code or alias" in value["label"])
    join = option["joins"][0]
    assert join["normalized_lookup_alternative"] == "REGION_ALIAS"
    parsed = parse_join_rules(
        "NORMALIZED_OR(EVENTS.REGION_VALUE, REGION_LOOKUP.REGION_CODE, REGION_LOOKUP.REGION_ALIAS)",
        [driver, target],
    )
    assert parsed[0]["normalized_lookup_alternative"] == "REGION_ALIAS"


def test_selected_fqn_join_candidates_validate_against_current_table_contracts() -> None:
    from unittest.mock import Mock
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.schema.common import TableRef

    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._describe_table = Mock(side_effect=lambda _name: {
        'column_contracts': [{'name': 'ID', 'type': 'NUMBER'},
                             {'name': 'PARENT_ID', 'type': 'NUMBER'}],
    })
    parent = TableRef(database='DB', schema='SRC', table='PARENTS')
    child = TableRef(database='DB', schema='SRC', table='CHILDREN')
    relationships, findings, _metrics = handler._validate_source_relationships(
        state={}, source_tables=[parent, child], reconcile=False,
        raw_relationships=[{
            'left_table': parent.qualified_name,
            'right_table': child.qualified_name,
            'join_type': 'LEFT',
            'conditions': [{'left_column': 'ID', 'right_column': 'PARENT_ID', 'operator': '='}],
            'source': 'HISTORICAL_CTE_KEY_CANDIDATE',
        }],
    )
    assert len(relationships) == 1
    assert findings == []


def test_transient_failures_stay_resumable_and_permanent_ones_do_not() -> None:
    from types import SimpleNamespace

    from app.agent_runs.models import RunStatus
    from app.agent_runs.recovery import can_resume, failure_code

    class _SqlError(Exception):
        def __init__(self, code):
            super().__init__("lock wait")
            self.sql_error_code = code

    assert failure_code(TimeoutError("Timed out while flushing durable trace events")) == "transient_failure"
    assert failure_code(ConnectionResetError("reset")) == "transient_failure"
    assert failure_code(_SqlError(625)) == "transient_failure"
    assert failure_code(PermissionError("no")) == "authorization_denied"
    assert failure_code(RuntimeError("unknown")) == "permanent_tool_failure"
    run = SimpleNamespace(status=RunStatus.FAILED, resume_attempt=0, policy=SimpleNamespace(max_resume_attempts=2),
                          cancel_requested_at=None, error_code="transient_failure", safe_error="")
    assert can_resume(run)


def test_precedent_join_columns_take_the_contract_spelling() -> None:
    """TMD scripts write `c.family_id`; quoted as "family_id" the join check and the draft fail to compile."""
    from unittest.mock import Mock
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers
    from app.schema.common import TableRef

    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._describe_table = Mock(side_effect=lambda _name: {
        'column_contracts': [{'name': 'ID', 'type': 'NUMBER'}, {'name': 'FAMILY_ID', 'type': 'NUMBER'},
                             {'name': 'ADDRESSABLE_TYPE', 'type': 'VARCHAR'}],
    })
    parent = TableRef(database='DB', schema='SRC', table='CONTACT_FAMILIES')
    child = TableRef(database='DB', schema='SRC', table='CONTACT_FAMILY_MEMBERS')
    relationships, findings, _metrics = handler._validate_source_relationships(
        state={}, source_tables=[parent, child], reconcile=False,
        raw_relationships=[{
            'left_table': child.qualified_name, 'right_table': parent.qualified_name, 'join_type': 'LEFT',
            'conditions': [{'left_column': 'family_id', 'right_column': 'id', 'operator': '='}],
            'literal_filters': [{'side': 'left', 'column': 'addressable_type', 'operator': '=', 'value': 'Crm::Contact'}],
            'source': 'HISTORICAL_CTE_KEY_CANDIDATE',
        }],
    )
    assert findings == []
    condition = relationships[0].conditions[0]
    assert (condition.left_column, condition.right_column) == ('FAMILY_ID', 'ID')
    assert relationships[0].literal_filters[0].column == 'ADDRESSABLE_TYPE'


def _fanout_handler(right_unique: int):
    from unittest.mock import Mock
    from app.agent_tools.workbench import WorkbenchWorkflowHandlers

    handler = WorkbenchWorkflowHandlers.__new__(WorkbenchWorkflowHandlers)
    handler._describe_table = Mock(side_effect=lambda _name: {
        'column_contracts': [{'name': 'ID', 'type': 'NUMBER'}, {'name': 'ACTIVITY_ID', 'type': 'NUMBER'},
                             {'name': 'CONTACT_ID', 'type': 'NUMBER'}]})
    handler._setting = lambda _name, default=None: default
    handler._tool = lambda _name: None
    import threading
    handler._domain_lock = threading.RLock()
    stats = {"LEFT_ROW_COUNT": 100, "LEFT_UNIQUE_KEY_COUNT": 100, "LEFT_NULL_KEY_COUNT": 0,
             "RIGHT_ROW_COUNT": 210, "RIGHT_UNIQUE_KEY_COUNT": right_unique, "RIGHT_NULL_KEY_COUNT": 0,
             "JOINED_ROW_COUNT": 210, "MATCHED_ROW_COUNT": 210, "ORPHAN_ROW_COUNT": 0, "MATCHED_LEFT_KEY_COUNT": 100}
    lookup = {**stats, "LEFT_ROW_COUNT": 210, "LEFT_UNIQUE_KEY_COUNT": 210, "RIGHT_ROW_COUNT": 100,
              "RIGHT_UNIQUE_KEY_COUNT": 100, "JOINED_ROW_COUNT": 210, "MATCHED_LEFT_KEY_COUNT": 210}

    def sql(query, *_args):
        # The link -> parent join is many-to-one; only the first join fans out.
        row = lookup if '"ACTIVITIES_CONTACTS" AS L' in query else stats
        return Mock(collect=lambda: [Mock(as_dict=lambda: row)])

    handler._session = Mock(sql=sql)
    return handler


def test_a_link_table_fanout_is_a_grain_question_not_a_blocker() -> None:
    from app.schema.common import TableRef

    activities, link, contacts = (TableRef(database='DB', schema='SRC', table=name)
                                  for name in ('ACTIVITIES', 'ACTIVITIES_CONTACTS', 'CONTACTS'))
    relationships = [
        {'left_table': activities.qualified_name, 'right_table': link.qualified_name, 'join_type': 'INNER',
         'conditions': [{'left_column': 'ID', 'right_column': 'ACTIVITY_ID', 'operator': '='}]},
        {'left_table': link.qualified_name, 'right_table': contacts.qualified_name, 'join_type': 'INNER',
         'conditions': [{'left_column': 'CONTACT_ID', 'right_column': 'ID', 'operator': '='}]},
    ]
    _models, findings, _metrics = _fanout_handler(right_unique=100)._validate_source_relationships(
        state={}, source_tables=[activities, link, contacts], reconcile=True, raw_relationships=relationships)
    grain = [item for item in findings if item['category'] == 'join_grain']
    assert grain and not grain[0]['blocking'] and 'ACTIVITIES_CONTACTS' in grain[0]['safe_summary']
    assert not [item for item in findings if item['category'] == 'join_fanout']


def test_a_fanout_from_a_duplicated_lookup_still_blocks() -> None:
    from app.schema.common import TableRef

    activities, codes = (TableRef(database='DB', schema='SRC', table=name) for name in ('ACTIVITIES', 'CODES'))
    _models, findings, _metrics = _fanout_handler(right_unique=100)._validate_source_relationships(
        state={}, source_tables=[activities, codes], reconcile=True, raw_relationships=[
            {'left_table': activities.qualified_name, 'right_table': codes.qualified_name, 'join_type': 'LEFT',
             'conditions': [{'left_column': 'ID', 'right_column': 'ACTIVITY_ID', 'operator': '='}]}])
    assert any(item['category'] == 'join_fanout' and item['blocking'] for item in findings)


@pytest.mark.parametrize('wrapper',['{query}','INSERT INTO DW.TARGET (ID) {query}'])
def test_saved_insert_preserves_historical_driver_and_active_cte_closure(wrapper):
    from app.agent_tools.workbench import _historical_sql_driving_source,_active_sql_lineage,_scoped_precedent_query
    from app.core.sql_parser import parse_sql_document
    query=('WITH UNUSED AS (SELECT ID FROM DB.SRC.OLD), SOURCE AS '
           '(SELECT c.ID FROM DB.SRC.CONTACTS c JOIN DB.SRC.ADDRESSES a ON c.ID=a.CONTACT_ID) '
           'SELECT ID FROM SOURCE')
    sql=wrapper.format(query=query)
    sources=['DB.SRC.CONTACTS','DB.SRC.ADDRESSES']
    assert _historical_sql_driving_source(sql,sources)=='DB.SRC.CONTACTS'
    refs,ctes=_active_sql_lineage(sql,parse_sql_document(sql))
    assert set(refs)==set(sources) and ctes=={'SOURCE'}
    assert _scoped_precedent_query(sql,allowed_sources=sources,target_columns=['ID'])['active_ctes']==['SOURCE']
