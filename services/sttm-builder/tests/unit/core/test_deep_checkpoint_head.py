from app.agent_runs.checkpoint import SnowflakeStageCheckpointSaver


def test_cold_parent_reads_cannot_rewind_latest_checkpoint():
    saver=SnowflakeStageCheckpointSaver(object())
    rows={key:{'CHECKPOINT_ID':key} for key in ['001','002','003']}
    reads=[]
    def fetch(thread, namespace, checkpoint_id=None, **kwargs):
        reads.append(checkpoint_id)
        return [rows[checkpoint_id or '003']]
    saver._rows=fetch
    saver._as_tuple=lambda row:row['CHECKPOINT_ID']
    config={'configurable':{'thread_id':'run:supervisor'}}
    assert saver.get_tuple(config)=='003'
    # LangGraph reconstructs delta channels by reading historical parents.
    assert saver.get_tuple({'configurable':{'thread_id':'run:supervisor','checkpoint_id':'002'}})=='002'
    assert saver.get_tuple({'configurable':{'thread_id':'run:supervisor','checkpoint_id':'001'}})=='001'
    assert saver.get_tuple(config)=='003'
    assert saver._latest_cache[('run:supervisor','')]=='003'
    assert reads==[None,'002','001']


def test_pending_plan_evidence_survives_restart_without_becoming_validated():
    from types import SimpleNamespace
    from app.agent_tools.capability_registry import CapabilityRegistry
    saved={}
    knowledge=SimpleNamespace(put=lambda kind,key,value,**kwargs:saved.update({key:value}),get=lambda kind,key:saved.get(key))
    def registry():
        item=object.__new__(CapabilityRegistry)
        item._knowledge=knowledge;item._active_run_id='run'
        item._validated_supervisor_plan=None;item._prepared_plan_candidate=None
        item._pending_supervisor_plan=None
        item._prepared_plan_candidates={};item._prepared_plan_review=None
        return item
    before=registry()
    before._prepared_plan_candidate={'source_preparation':{'driving_source':'DB.S.T'}}
    before._pending_supervisor_plan={'source_preparation':{'driving_source':'DB.S.T'},'auto_map':{'mapping_evidence':[{'target_column':'TYPE','transformation':"'Automatic'"}]}}
    before._prepared_plan_review={'unresolved':['missing approved Value'],'plan_candidate':before._prepared_plan_candidate}
    before._persist_plan_state()
    after=registry();after._restore_plan_state('run')
    assert after._prepared_plan_candidate==before._prepared_plan_candidate
    assert after._prepared_plan_review==before._prepared_plan_review
    assert after._pending_supervisor_plan==before._pending_supervisor_plan
    assert after._validated_supervisor_plan is None
    foreign=registry();foreign._restore_plan_state('another-run')
    assert foreign._prepared_plan_candidate is None


def test_prepared_plan_reference_materializes_full_definition_without_trusting_foreign_refs():
    import pytest
    from copy import deepcopy
    from app.agent_tools.capability_registry import CapabilityRegistry
    registry=object.__new__(CapabilityRegistry)
    registry._active_run_id='run'
    registry._prepared_plan_candidate={'normalized_intent':'Create draft',
        'source_preparation':{'driving_source':'DB.S.T','supporting_sources':['DB.S.NOTES'],
                              'unresolved_items':['missing business Value']},
        'auto_map':{'mapping_evidence':[{'target_column':'ID','source_columns':['DB.S.T.ID'],'mapping_mode':'direct'}]}}
    original=deepcopy(registry._prepared_plan_candidate)
    reference=registry._prepared_plan_reference()
    complete=registry._materialize_plan_submission({'prepared_plan_ref':reference,
        'source_preparation':{'relationships':[{'left':'DB.S.T.ID','right':'DB.S.NOTES.ID'}]},
        'project_decision':{'force_new':True,'project_name':'Isolated test'}})
    assert complete['auto_map']==original['auto_map']
    assert complete['source_preparation']['unresolved_items']==['missing business Value']
    assert complete['source_preparation']['supporting_sources']==['DB.S.NOTES']
    assert registry._prepared_plan_candidate==original
    short=registry._materialize_plan_submission({'prepared_plan_ref':reference,'changes':{
        'source_preparation':{'relationships':[]},'project_decision':{'force_new':True,'project_name':'Chosen'}}})
    assert short['source_preparation']['driving_source']=='DB.S.T'
    assert short['auto_map']==original['auto_map']
    with pytest.raises(ValueError,match='conflicting'):
        registry._materialize_plan_submission({'prepared_plan_ref':reference,'changes':{'project_decision':{}},'project_decision':{}})
    registry._active_run_id='another-run'
    with pytest.raises(ValueError,match='stale'):
        registry._materialize_plan_submission({'prepared_plan_ref':reference})
    assert registry._materialize_plan_submission({'normalized_intent':'legacy'})=={'normalized_intent':'legacy'}


def test_reference_survives_variant_numeric_roundtrip_and_completed_plan_retry():
    from copy import deepcopy
    from app.agent_tools.capability_registry import CapabilityRegistry
    registry=object.__new__(CapabilityRegistry);registry._active_run_id='run'
    registry._prepared_plan_candidate={'source_preparation':{'driving_source':'DB.S.T'},'auto_map':{'expected_coverage':1.0,'score':0.0}}
    reference=registry._prepared_plan_reference()
    base=deepcopy(registry._prepared_plan_candidate)
    registry._prepared_plan_candidate['auto_map']={'expected_coverage':1,'score':0}
    assert registry._prepared_plan_reference()==reference
    registry._prepared_plan_candidates={'DB.T.TARGET':base}
    registry._prepared_plan_candidate={'normalized_intent':'Completed plan','_deep_supervisor_validated':True}
    result=registry._materialize_plan_submission({'prepared_plan_ref':reference,'changes':{'normalized_intent':'Requested draft'}})
    assert result['auto_map']==base['auto_map']
    registry._prepared_plan_candidate=deepcopy(base)
    registry._prepared_plan_candidate['auto_map']['expected_coverage']='1'
    assert registry._prepared_plan_reference()!=reference


def test_verified_join_receipt_clears_only_stale_join_findings_without_plan_approval():
    from app.agent_tools.capability_registry import CapabilityRegistry
    registry=object.__new__(CapabilityRegistry)
    candidate={'source_preparation':{'driving_source':'DB.S.A','supporting_sources':['DB.S.B'],
        'relationships':[{'left_table':'DB.S.A','right_table':'DB.S.B',
                          'conditions':[{'left_column':'ID','right_column':'A_ID'}]}]}}
    registry._validated_supervisor_plan=None
    registry._prepared_plan_review={'unresolved':['Current relationship evidence has no join path to DB.S.B'],
                                    'plan_candidate':{'source_preparation':{}}}
    registry._refresh_verified_join_review(candidate)
    assert registry._prepared_plan_review is None
    assert registry._validated_supervisor_plan is None
    registry._prepared_plan_review={'unresolved':['Missing current business Value'], 'plan_candidate':{}}
    registry._refresh_verified_join_review(candidate)
    assert registry._prepared_plan_review['unresolved']==['Missing current business Value']
    assert registry._prepared_plan_review['plan_candidate']==candidate


def _reviewed_join_registry():
    from copy import deepcopy
    from types import SimpleNamespace
    from app.agent_tools.capability_registry import CapabilityRegistry
    from app.agent_runtime.execution import ExecutionBudget
    from app.agent_runs.models import ToolResult

    driver, address, target = 'DB.SRC.CONTACTS', 'DB.SRC.ADDRESSES', 'DB.TGT.ACCOUNTS'
    missing = f'Current relationship evidence has no join path to {driver}: {address}'
    context = {'effective_run_mode': 'plan', 'authorized_source_scope': [driver, address],
               'authorized_target_scope': [target], 'prompt': 'Map accounts from DB.SRC'}
    columns = {driver: ['ID'], address: ['ADDRESSABLE_ID', 'ADDRESSABLE_TYPE']}
    workbench = SimpleNamespace(inspect_table_contract=lambda table: ToolResult(
        status='succeeded', summary='Current contract', data={'columns': columns[table]}))
    registry = CapabilityRegistry(context_provider=lambda: context, workflow_executor=lambda *_: {},
        workbench=workbench, budget=ExecutionBudget(model_limit=0, tool_limit=20))
    registry.tools()  # Install the production validator, not a success stub.
    registry._active_run_id = 'join-receipts'
    candidate = {'normalized_intent': 'Map accounts', 'source_preparation': {
        'driving_source': driver, 'supporting_sources': [address], 'target_table': target,
        'relationships': [], 'unresolved_items': [missing],
        'derived_sources': [{'name': 'BillingAddress', 'sql':
            f'SELECT ADDRESSABLE_ID AS CONTACT_ID FROM {address}',
            'base_source_tables': [address]}],
        'value_bindings': [{'name': 'RecordTypeId', 'placeholder': '{{RecordTypeId}}',
                            'source': 'historical_sql', 'target_columns': ['ID']}]},
        'auto_map': {'target_columns': ['ID'], 'mapping_evidence': [
            {'target_column': 'ID', 'source_columns': [driver + '.ID'], 'mapping_mode': 'direct'}]},
        'execution_steps': [{'sequence': 1, 'title': 'Compile mapping', 'description': 'Compile after approval',
                             'phase': 'validation', 'query_kind': 'mapping', 'dynamic_sql': True,
                             'runs_after_approval': True, 'runs_before_approval': False}]}
    registry._prepared_plan_candidate = deepcopy(candidate)
    registry._pending_supervisor_plan = deepcopy(candidate)
    registry._prepared_plan_candidates = {target: deepcopy(candidate), 'DB.TGT.OTHER': {'untouched': True}}
    registry._prepared_plan_review = {'target_table': target, 'unresolved': [missing],
                                    'plan_candidate': deepcopy(candidate),
                                    'historical_sources': ['DB.HISTORY.CONTACTS']}
    saved = {}
    registry._knowledge = SimpleNamespace(
        put=lambda kind, key, value, **kwargs: saved.update({key: deepcopy(value)}),
        get=lambda kind, key: deepcopy(saved.get(key)))
    join = {'left_table': address, 'right_table': driver, 'join_type': 'LEFT',
            'conditions': [{'left_column': 'ADDRESSABLE_ID', 'right_column': 'ID'}],
            'literal_filters': [{'side': 'left', 'column': 'ADDRESSABLE_TYPE',
                                 'operator': '=', 'value': 'Crm::Contact'}],
            'source': 'RELATIONSHIP_GRAPH'}
    return registry, join, saved


def test_reviewed_join_refresh_survives_real_value_validation_failure_and_restart():
    from copy import deepcopy
    from app.agent_runtime.deepagents_runtime import DeepAgentsRuntime
    from app.agent_runtime.interface import RuntimeInvocation
    from app.agent_runs.models import EffortLevel

    registry, join, saved = _reviewed_join_registry()
    target = 'DB.TGT.ACCOUNTS'
    assert registry.validate_prepared_plan()['error_code'] == 'source_design_incomplete'
    result = registry.apply_reviewed_join_path([join])
    assert result['error_code'] == 'value_bindings_unresolved', result
    assert registry.prepared_plan_review is None
    assert registry.validated_supervisor_plan is None
    candidate = registry.prepared_plan_candidate
    assert candidate['source_preparation']['unresolved_items'] == []
    assert candidate['source_preparation']['relationships'][0]['literal_filters'] == join['literal_filters']
    assert registry._prepared_plan_candidates[target] == candidate
    assert registry._prepared_plan_candidates['DB.TGT.OTHER'] == {'untouched': True}
    assert registry._pending_supervisor_plan == candidate
    retained = saved['plan_state:join-receipts']
    assert retained['prepared_plan_candidate'] == candidate
    assert retained['prepared_plan_review'] is None
    assert retained['validated_supervisor_plan'] is None

    restarted, _, _ = _reviewed_join_registry()
    restarted._knowledge = registry._knowledge
    restarted._restore_plan_state('join-receipts')
    assert restarted.prepared_plan_candidate == candidate
    assert restarted.validate_prepared_plan()['error_code'] == 'value_bindings_unresolved'
    assert restarted.apply_reviewed_join_path([join])['error_code'] == 'value_bindings_unresolved'
    assert restarted.prepared_plan_candidate == candidate

    runtime = object.__new__(DeepAgentsRuntime)
    runtime._registry = registry
    runtime._active_invocation = RuntimeInvocation(run_id='join-receipts', thread_id='join-receipts',
        prompt='Map accounts', effort=EffortLevel.LIGHT, workflow_input={'run_mode': 'plan'})
    runtime._trace = lambda *_: None
    blocked = runtime._retain_blocked_plan({'status': 'NEEDS_REVIEW', 'review_items': [
        {'category': result['error_code'], 'blocking': True, 'safe_summary': result['summary']}]})
    assert result['summary'] in blocked['assistant_message']
    assert 'no join path' not in blocked['assistant_message']
    assert blocked['migration_plan']['status'] == 'blocked'
    assert not blocked.get('approved_plan_hash')
    assert not blocked.get('mapping_results')

    # Satisfying a different contract in this offline fixture reaches real host
    # validation; it is not approval, SQL compilation, or an executed draft.
    ready = deepcopy(candidate)
    ready['source_preparation']['value_bindings'] = []
    assert registry._validate_prepared_candidate(ready)['status'] == 'succeeded'
    assert registry.validated_supervisor_plan['_deep_supervisor_validated'] is True
    assert not registry.validated_supervisor_plan.get('approved_plan_hash')


def test_reviewed_join_refresh_keeps_unrelated_review_and_historical_evidence():
    registry, join, saved = _reviewed_join_registry()
    registry._prepared_plan_review['unresolved'].append('Missing current business Value')
    result = registry.apply_reviewed_join_path([join])
    assert result['error_code'] == 'value_bindings_unresolved'
    review = registry.prepared_plan_review
    assert review['unresolved'] == ['Missing current business Value']
    assert review['historical_sources'] == ['DB.HISTORY.CONTACTS']
    assert review['plan_candidate'] == registry.prepared_plan_candidate
    assert saved['plan_state:join-receipts']['prepared_plan_review'] == review


def test_reviewed_join_refresh_does_not_replace_another_pending_target():
    from copy import deepcopy
    registry, join, _ = _reviewed_join_registry()
    pending = deepcopy(registry._pending_supervisor_plan)
    pending['source_preparation']['target_table'] = 'DB.TGT.OTHER'
    registry._pending_supervisor_plan = deepcopy(pending)
    assert registry.apply_reviewed_join_path([join])['error_code'] == 'value_bindings_unresolved'
    assert registry._pending_supervisor_plan == pending
    assert registry.prepared_plan_candidate['source_preparation']['target_table'] == 'DB.TGT.ACCOUNTS'
    assert registry._prepared_plan_candidates['DB.TGT.OTHER'] == {'untouched': True}


def test_reviewed_join_refresh_still_rejects_invalid_derived_source():
    registry, join, _ = _reviewed_join_registry()
    registry._pending_supervisor_plan['source_preparation']['value_bindings'] = []
    registry._pending_supervisor_plan['source_preparation']['derived_sources'][0]['sql'] = (
        'SELECT ADDRESSABLE_ID FROM DB.HISTORY.ADDRESSES')
    result = registry.apply_reviewed_join_path([join])
    assert result['error_code'] == 'derived_output_contract_invalid', result
    assert registry.prepared_plan_review is None
    assert registry.validated_supervisor_plan is None


def test_reviewed_join_rejects_incomplete_or_invalid_receipts_without_refresh():
    from copy import deepcopy
    registry, join, saved = _reviewed_join_registry()
    original = deepcopy(registry.prepared_plan_candidate)
    review = deepcopy(registry.prepared_plan_review)
    assert registry.apply_reviewed_join_path([])['error_code'] == 'join_graph_incomplete'
    invalid = {**join, 'conditions': [{'left_column': 'MISSING', 'right_column': 'ID'}]}
    assert registry.apply_reviewed_join_path([invalid])['error_code'] == 'join_column_invalid'
    foreign = {**join, 'left_table': 'DB.HISTORY.ADDRESSES'}
    assert registry.apply_reviewed_join_path([foreign])['error_code'] == 'join_scope_invalid'
    assert registry.prepared_plan_candidate == original
    assert registry.prepared_plan_review == review
    assert not saved
    assert registry.validated_supervisor_plan is None


def test_latest_plan_restore_is_not_limited_by_activity_page_or_foreign_turn():
    from app.agent_runs.models import AgentRunEvent
    from app.agent_runs.repository import InMemoryAgentRunRepository
    repository = InMemoryAgentRunRepository()
    def append(kind, turn, number):
        return repository.append_event(AgentRunEvent(event_id=f'e{number}', run_id='run',
            turn_id=turn, event_type=kind, status='succeeded', safe_summary='Activity'))
    old = append('plan.updated', 'current', 0)
    for index in range(1, 550):
        append('tool.completed', 'current', index)
    current = append('plan.updated', 'current', 550)
    append('plan.updated', 'foreign', 551)
    assert repository.latest_event_by_type('run', 'plan.updated', turn_id='current').event_id == current.event_id
    assert repository.latest_event_by_type('run', 'plan.updated', turn_id=None) is None
    assert repository.latest_event_by_type('another-run', 'plan.updated', turn_id='current') is None
    assert old.event_id != current.event_id


def test_latest_native_event_uses_turn_identity_from_existing_event_payload():
    from app.agent_runs.repository import SnowflakeAgentRunRepository
    calls=[]
    class Session:
        def sql(self,query,params):calls.append((query,params));return self
        def collect(self):return []
    repository=SnowflakeAgentRunRepository(Session(),database='D',schema='S')
    assert repository.latest_event_by_type('R','plan.updated',turn_id='T') is None
    query,params=calls[0]
    assert 'EVENT_DATA:turn_id' in query
    assert '(TURN_ID=' not in query
    assert params==['R','plan.updated','T']
