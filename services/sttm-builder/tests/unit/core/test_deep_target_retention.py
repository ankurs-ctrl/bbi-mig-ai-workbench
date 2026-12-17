"""Offline regression of the actual registry -> restart -> final result path."""
from copy import deepcopy
import json

import pytest

from app.agent_runs.models import EffortLevel, ToolResult
from app.agent_runtime.deepagents_runtime import DeepAgentsRuntime
from app.agent_runtime.interface import RuntimeInvocation
from app.agent_runtime.run_knowledge import RunKnowledge
from app.agent_tools.capability_registry import SourceScope
from tests.unit.core.test_deep_multi_target import _MultiTargetWorkbench, _registry


class Knowledge(RunKnowledge):
    def __init__(self):
        self.saved = {}
        super().__init__(scope='run:multi-run', access_scope='test', run_id='multi-run', ttl_seconds=3600,
                         writer=self.save)

    def save(self, rows):
        for row in rows:
            self.saved[(row['kind'], row['key'])] = json.loads(json.dumps(row))


class BlockedWorkbench(_MultiTargetWorkbench):
    driving = {}
    columns = {f'DB.TGT.TARGET_{index}': ['ID', 'NAME'] for index in range(10)}


def prepare(registry, targets):
    return next(tool for tool in registry.tools() if tool.name == 'prepare_multi_target_evidence').invoke(
        {'target_tables': targets})


def restart(before, workbench):
    after = _registry(workbench)
    before._knowledge.flush()
    after._knowledge = Knowledge()
    after._knowledge.hydrate(list(before._knowledge.saved.values()))
    after._restore_plan_state('multi-run')
    return after


def runtime(registry, workflow=None):
    instance = object.__new__(DeepAgentsRuntime)
    instance._registry = registry
    instance._budget = registry._budget
    instance._workflow_result = workflow
    instance._trace = lambda *args: None
    instance._active_invocation = RuntimeInvocation(run_id='multi-run', thread_id='thread', prompt='Prepare a plan',
        effort=EffortLevel.HIGH, workflow_input={'run_mode': 'plan'})
    return instance


@pytest.mark.parametrize('workflow_boundary', [False, True])
def test_ten_blocked_targets_survive_actual_final_retention_and_restart(workflow_boundary):
    workbench = BlockedWorkbench()
    registry = _registry(workbench)
    registry._knowledge = Knowledge()
    targets = list(workbench.columns)
    result = prepare(registry, targets)
    assert result['status'] == 'needs_input'
    assert registry.prepared_plan_candidate is None
    assert registry.validated_supervisor_plan is None
    after = restart(registry, workbench)
    assert after._multi_target_active
    assert after._multi_target_outcome == registry._multi_target_outcome
    assert after.prepared_plan_review['multi_target_outcome']['requested_targets'] == targets
    boundary = DeepAgentsRuntime._evidence_boundary_state(after.prepared_plan_review, None) if workflow_boundary else None
    final = runtime(after, boundary)._to_result({'assistant_message': 'Only the last target was considered.'})
    assert final.status == 'NEEDS_REVIEW'
    plan = final.workflow_state['migration_plan']
    assert plan['status'] == 'blocked' and plan['mapping_specs'] == []
    assert plan['source_preparation'] == {}
    assert plan['requested_targets'] == targets
    assert len(plan['multi_target_outcome']['targets']) == 10
    for item in plan['multi_target_outcome']['targets']:
        assert item['target_table'].rsplit('.', 1)[-1] in final.assistant_message
        assert item['plan_candidate']['auto_map']['target_columns'] == ['ID', 'NAME']
        assert item['evidence']['target_contract']['columns'] == ['ID', 'NAME']
        assert item['unresolved']
    assert final.assistant_message == final.workflow_state['assistant_message']
    assert after.validate_prepared_plan()['error_code'] == 'prepared_plan_unavailable'


def test_mixed_ready_targets_keep_blocked_evidence_without_fabricating_specs():
    registry = _registry(_MultiTargetWorkbench())
    registry._knowledge = Knowledge()
    targets = ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES', 'DB.TGT.CALLS']
    prepare(registry, targets)
    after = restart(registry, _MultiTargetWorkbench())
    assert after.validated_supervisor_plan
    assert {item['target_table'] for item in after.validated_supervisor_plan['mapping_specs']} == set(targets) - {'DB.TGT.NOTES'}
    retained = runtime(after)._to_result({'assistant_message': 'Plan not submitted'})
    plan = retained.workflow_state['migration_plan']
    assert len(plan['mapping_specs']) == 2
    assert [item['target_table'] for item in plan['multi_target_outcome']['targets']] == targets
    assert [item['status'] for item in plan['multi_target_outcome']['targets']] == ['ready', 'needs_research', 'ready']
    assert plan['project_decision']['operation'] == 'create'
    # Display-only evidence must not mutate an already immutable approval payload.
    immutable = {'plan_hash': 'approved-hash', 'mapping_specs': deepcopy(after.validated_supervisor_plan['mapping_specs'])}
    waiting = {'status': 'AWAITING_CONFIRMATION', 'migration_plan': immutable,
               '__interrupt__': [{'category': 'plan_approval'}]}
    final = runtime(after, waiting)._to_result({})
    assert final.status == 'AWAITING_CONFIRMATION'
    assert final.workflow_state['migration_plan']['plan_hash'] == 'approved-hash'
    assert final.workflow_state['migration_plan']['mapping_specs'] == immutable['mapping_specs']
    assert 'multi_target_outcome' not in immutable
    assert len(final.workflow_state['migration_plan']['multi_target_outcome']['targets']) == 3


def test_unavailable_target_retains_request_order_and_error_after_restart():
    class Workbench(_MultiTargetWorkbench):
        def inspect_table_contract(self, table):
            if table == 'DB.TGT.NOTES':
                return ToolResult(status='failed', summary='Contract lookup timed out', error_code='timeout')
            return super().inspect_table_contract(table)
    registry = _registry(Workbench())
    registry._knowledge = Knowledge()
    targets = ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES', 'DB.TGT.CALLS']
    prepare(registry, targets)
    after = restart(registry, Workbench())
    entries = after._multi_target_outcome['targets']
    assert [item['target_table'] for item in entries] == targets
    assert entries[1]['status'] == 'unavailable'
    assert entries[1]['unresolved'] == ['Contract lookup timed out']


def test_interrupted_batch_does_not_persist_the_last_single_target_as_aggregate():
    class Interrupted(BlockedWorkbench):
        def prepare_migration_evidence(self, context, **kwargs):
            if kwargs['target_table'] == 'DB.TGT.TARGET_1':
                from app.agent_runtime.execution import BudgetExceededError
                raise BudgetExceededError('stopped')
            return super().prepare_migration_evidence(context, **kwargs)
    from app.agent_runtime.execution import BudgetExceededError
    registry = _registry(Interrupted())
    registry._knowledge = Knowledge()
    with pytest.raises(BudgetExceededError):
        prepare(registry, list(BlockedWorkbench.columns))
    after = restart(registry, Interrupted())
    assert after.prepared_plan_candidate is None
    assert after.validated_supervisor_plan is None
    targets = after._multi_target_outcome['targets']
    assert len(targets) == 10
    assert targets[0]['plan_candidate']['auto_map']['target_columns'] == ['ID', 'NAME']
    assert targets[-1]['status'] == 'pending'


def scoped_registry(prompt='Use sources from DB.SCH_FT_PITT_SOURCE; learn from DB.SCH_IFAM history.'):
    registry = _registry(_MultiTargetWorkbench())
    context = registry._context_provider()
    registry._context_provider = lambda: {**context, 'prompt': prompt}
    return registry


@pytest.mark.parametrize('prompt', [
    'Use sources from DB.SCH_FT_PITT_SOURCE; learn from DB.SCH_IFAM history.',
    'Targets DB.TGT.NOTES from source schema SCH_FT_PITT_SOURCE. Earlier IFAM mappings are guidance.',
    'Use source schema DB.SCH_FT_PITT_SOURCE and read historical DB.SCH_IFAM mappings.',
    'Use source schema DB.SCH_FT_PITT_SOURCE; inspect saved mappings from schema DB.SCH_IFAM.',
    'Use source schema DB.SCH_FT_PITT_SOURCE. The saved mappings used sources from DB.SCH_IFAM.',
    'Use source schema DB.SCH_FT_PITT_SOURCE; inspect sources from DB.SCH_IFAM used in earlier mappings.',
    'Use source schema DB.SCH_FT_PITT_SOURCE and inspect saved mappings with source schema DB.SCH_IFAM.',
])
def test_current_scope_does_not_promote_history(prompt):
    registry = scoped_registry(prompt)
    assert registry._within_current_source_scope('DB.SCH_FT_PITT_SOURCE.NOTES')
    assert not registry._within_current_source_scope('DB.SCH_IFAM.NOTES')
    registry._catalog_candidates.update(['DB.TGT.NOTES', 'DB.SCH_IFAM.NOTES'])
    tool = next(tool for tool in registry.tools() if tool.name == 'prepare_migration_evidence')
    result = tool.invoke({'target_table': 'DB.TGT.NOTES', 'source_tables': ['DB.SCH_IFAM.NOTES']})
    assert result['error_code'] == 'current_source_scope_mismatch'
    review = {'precedents': [{'driver': 'DB.SCH_IFAM.NOTES', 'source_tables': ['DB.SCH_IFAM.NOTES']}]}
    assert registry.verify_retained_source_designs('DB.TGT.NOTES', review) == []
    registry._recovery_state = {'source_design_checks': {'DB.SCH_IFAM.NOTES': {'status': 'verified'}}}
    assert registry.prepare_verified_source_design('DB.TGT.NOTES', {'tables': ['DB.SCH_IFAM.NOTES']}) is None


@pytest.mark.parametrize('prompt,expected', [
    ('Use source schema DB.CURRENT; inspect saved mappings from schema DB.OLD',
     {('DB', 'CURRENT')}),
    ('Use source schema DB.OLD; inspect saved mappings from schema DB.HISTORY.',
     {('DB', 'OLD')}),
    ('Use source schemas DB.CURRENT, DB.REF; inspect saved mappings from schema DB.OLD.',
     {('DB', 'CURRENT'), ('DB', 'REF')}),
    ('Use source schema DB.CURRENT and source schema DB.REF. Historical sources are DB.OLD.',
     {('DB', 'CURRENT'), ('DB', 'REF')}),
    ('Use source schema "Db.With.Dot"."Current; Schema"; inspect saved mappings from schema DB.OLD.',
     {('Db.With.Dot', 'Current; Schema')}),
    ('Use sources from "Db"."Cur""rent"."Table"; inspect historical sources from DB.OLD.',
     {('Db', 'Cur"rent', 'Table')}),
])
def test_explicit_current_clauses_keep_lists_and_quoted_identifiers(prompt, expected):
    registry = scoped_registry(prompt)
    kind = 'table' if prompt.startswith('Use sources from "Db"') else 'schema'
    assert registry._current_source_scopes() == {SourceScope(kind, parts) for parts in expected}
    if ('DB', 'OLD') not in expected:
        assert not registry._within_current_source_scope('DB.OLD.NOTES')


def test_structured_source_scope_is_not_expanded_by_historical_sentences():
    registry = scoped_registry('Inspect saved mappings from schema DB.OLD with sources from DB.OLD.')
    context = registry._context_provider()
    registry._context_provider = lambda: {**context, 'authorized_source_scope': ['DB.CURRENT.NOTES']}
    assert registry._current_source_scopes() == {SourceScope('schema', ('DB', 'CURRENT'))}
    assert not registry._within_current_source_scope('DB.OLD.NOTES')


def test_scope_resolution_cannot_replace_explicit_current_schema(monkeypatch):
    from app.agent_tools import source_orientation
    registry = scoped_registry()
    monkeypatch.setattr(source_orientation, 'resolve', lambda *args: ToolResult(status='succeeded', summary='Historical', data={
        'resolution': 'resolved', 'recommended_scope': {'database': 'DB', 'schema': 'SCH_IFAM'}}))
    result = next(tool for tool in registry.tools() if tool.name == 'resolve_source_scope').invoke({'project_id': 'old'})
    assert result['data']['resolution'] == 'unresolved'
    assert registry._source_resolution['resolution'] == 'unresolved'
    assert result['data']['historical_scope_candidates'][0]['schema'] == 'SCH_IFAM'


def test_scout_cannot_drop_an_out_of_scope_driver_and_promote_its_support():
    class Workbench(BlockedWorkbench):
        def scout_target_sources(self, *args, **kwargs):
            return {'sources': ['DB.SCH_IFAM.NOTES', 'DB.SCH_FT_PITT_SOURCE.MEMBERS'], 'reason': ''}
    registry = _registry(Workbench())
    context = registry._context_provider()
    registry._context_provider = lambda: {**context, 'prompt': 'Use source schema DB.SCH_FT_PITT_SOURCE'}
    prepare(registry, list(BlockedWorkbench.columns)[:2])
    for item in registry._multi_target_outcome['targets']:
        assert item['status'] == 'needs_research'
        assert item['selected_sources'] == []
        assert item['source_scout']['reason'] == 'current_source_scope_mismatch'


def test_requested_but_unprepared_target_is_retained_without_inventing_evidence():
    registry = _registry(_MultiTargetWorkbench())
    context = registry._context_provider()
    registry._context_provider = lambda: {**context, 'prompt': 'Plan targets: DB.TGT.HOUSEHOLD, DB.TGT.CALLS, DB.TGT.NOTES'}
    prepare(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.CALLS'])
    notes = registry._multi_target_outcome['targets'][-1]
    assert notes['target_table'] == 'DB.TGT.NOTES' and notes['status'] == 'pending'
    assert 'plan_candidate' not in notes


def test_current_source_scope_ignores_generic_and_historical_source_narration():
    registry = scoped_registry('Inspect source candidates and historical sources from DB.SCH_IFAM; use source schema DB.SCH_FT_PITT_SOURCE.')
    assert registry._current_source_scopes() == {SourceScope('schema', ('DB', 'SCH_FT_PITT_SOURCE'))}
    assert not registry._within_current_source_scope('DB.SCH_IFAM.NOTES')
    registry = scoped_registry('Inspect source candidates and prepare the plan.')
    assert registry._current_source_scopes() == set()


def test_real_approval_hash_is_unchanged_when_research_is_attached():
    from app.agent_runs.contracts import MigrationPlanArtifactV1
    registry = _registry(_MultiTargetWorkbench())
    prepare(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES'])
    artifact = MigrationPlanArtifactV1(plan_id='p', run_id='multi-run', thread_id='thread', original_request='Plan',
        normalized_intent='Plan', context_hash='context', source_preparation={'target_table': 'DB.TGT.HOUSEHOLD'}, auto_map={})
    plan = artifact.model_dump(mode='json')
    state = {'migration_plan': plan, '__interrupt__': [{'category': 'plan_approval', 'plan': plan}]}
    retained = runtime(registry)._retain_target_research(state)
    assert MigrationPlanArtifactV1.model_validate(retained['migration_plan']).plan_hash == artifact.plan_hash
    assert retained['__interrupt__'][0]['plan']['multi_target_outcome']['requested_targets'] == ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES']
    assert 'multi_target_outcome' not in plan


class RepairWorkbench(_MultiTargetWorkbench):
    def __init__(self):
        self.prepared = []
        self.inspected = []
        self.contract_changes = {}

    def inspect_table_contract(self, table):
        self.inspected.append(table)
        columns = self.contract_changes.get(table, self.columns.get(table, ['ID', 'NAME']))
        return ToolResult(status='succeeded', summary='Verified', data={'columns': columns,
            'column_contracts': [{'name': name, 'type': 'TEXT'} for name in columns]})

    def prepare_migration_evidence(self, context, *, source_tables, target_table, precedent_project_ids):
        self.prepared.append((target_table, list(source_tables)))
        self.driving = {**self.driving, target_table: source_tables[0] if source_tables else None}
        return super().prepare_migration_evidence(context, source_tables=source_tables,
            target_table=target_table, precedent_project_ids=precedent_project_ids)


def repair(registry, targets, sources):
    registry._catalog_candidates.update(value for values in sources.values() for value in values)
    return next(tool for tool in registry.tools() if tool.name == 'prepare_multi_target_evidence').invoke(
        {'target_tables': targets, 'sources_by_target': sources})


@pytest.mark.parametrize('restarted', [False, True])
def test_repair_keeps_ready_specs_and_selected_sources_without_rediscovery(restarted):
    workbench = RepairWorkbench()
    registry = _registry(workbench)
    registry._knowledge = Knowledge()
    targets = ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES', 'DB.TGT.CALLS']
    result = repair(registry, targets, {'HOUSEHOLD': ['DB.SRC.CHOSEN'], 'CALLS': ['DB.SRC.CALLS']})
    assert result['data']['plan_validation']['status'] == 'succeeded'
    before = deepcopy(registry.validated_supervisor_plan['mapping_specs'])
    entries = deepcopy(registry._multi_target_outcome['targets'])
    if restarted:
        workbench = RepairWorkbench()
        registry = restart(registry, workbench)
    workbench.prepared.clear()
    workbench.inspected.clear()
    result = repair(registry, ['DB.TGT.NOTES'], {'NOTES': ['DB.SRC.NOTES']})
    assert result['data']['plan_validation']['status'] == 'succeeded', result
    after = registry.validated_supervisor_plan['mapping_specs']
    assert [spec for spec in after if spec['target_table'] != 'DB.TGT.NOTES'] == before
    assert [target for target, sources in workbench.prepared] == ['DB.TGT.NOTES']
    assert [item['target_table'] for item in registry._multi_target_outcome['targets']] == targets
    assert registry._multi_target_outcome['targets'][0]['selected_sources'] == entries[0]['selected_sources']
    assert all(item['status'] == 'ready' for item in registry._multi_target_outcome['targets'])
    if restarted:
        assert {'DB.TGT.HOUSEHOLD', 'DB.SRC.CHOSEN', 'DB.TGT.CALLS', 'DB.SRC.CALLS'} <= set(workbench.inspected)
    restored = restart(registry, RepairWorkbench())
    assert restored._multi_target_outcome == registry._multi_target_outcome
    assert len(runtime(restored)._to_result({}).workflow_state['migration_plan']['mapping_specs']) == 3


@pytest.mark.parametrize('changed', ['DB.TGT.HOUSEHOLD', 'DB.SRC.CHOSEN'])
def test_restart_does_not_blindly_trust_retained_ready_contracts(changed):
    registry = _registry(RepairWorkbench())
    registry._knowledge = Knowledge()
    repair(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES'], {'HOUSEHOLD': ['DB.SRC.CHOSEN']})
    workbench = RepairWorkbench()
    workbench.contract_changes[changed] = ['CHANGED']
    after = restart(registry, workbench)
    result = repair(after, ['DB.TGT.NOTES'], {'NOTES': ['DB.SRC.NOTES']})
    household = after._multi_target_outcome['targets'][0]
    assert household['status'] == 'needs_research'
    assert household['error_code'] == 'retained_contract_changed'
    assert household['selected_sources'] == ['DB.SRC.CHOSEN']
    assert [target for target, sources in workbench.prepared] == ['DB.TGT.NOTES']
    assert [item['target_table'] for item in result['data']['ready_mappings']] == ['DB.TGT.NOTES']


def test_same_claim_repairs_use_verified_contract_cache_without_researching_ready_targets():
    workbench = RepairWorkbench()
    registry = _registry(workbench)
    repair(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES'], {'HOUSEHOLD': ['DB.SRC.CHOSEN']})
    workbench.inspected.clear()
    repair(registry, ['DB.TGT.NOTES'], {'NOTES': ['DB.SRC.NOTES']})
    assert 'DB.TGT.HOUSEHOLD' not in workbench.inspected
    assert 'DB.SRC.CHOSEN' not in workbench.inspected


def test_requested_repair_reuses_retained_source_choice_after_contract_change():
    registry = _registry(RepairWorkbench())
    registry._knowledge = Knowledge()
    repair(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES'], {'HOUSEHOLD': ['DB.SRC.CHOSEN']})
    workbench = RepairWorkbench()
    workbench.contract_changes['DB.SRC.CHOSEN'] = ['CHANGED']
    after = restart(registry, workbench)
    repair(after, ['DB.TGT.NOTES'], {'NOTES': ['DB.SRC.NOTES']})
    workbench.prepared.clear()
    result = repair(after, ['DB.TGT.HOUSEHOLD'], {})
    assert workbench.prepared == [('DB.TGT.HOUSEHOLD', ['DB.SRC.CHOSEN'])]
    assert result['data']['plan_validation']['status'] == 'succeeded'


def test_retention_fails_closed_when_selected_source_contract_is_unavailable():
    class Missing(RepairWorkbench):
        def inspect_table_contract(self, table):
            if table == 'DB.SRC.CHOSEN':
                return ToolResult(status='failed', summary='Source no longer visible')
            return super().inspect_table_contract(table)
    registry = _registry(Missing())
    result = repair(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES'], {'HOUSEHOLD': ['DB.SRC.CHOSEN']})
    assert result['data']['ready_mappings'] == []
    assert registry._multi_target_outcome['targets'][0]['error_code'] == 'contract_unavailable'
    assert registry.validated_supervisor_plan is None


def test_repair_does_not_retry_unrequested_unresolved_targets_or_truncate_ready_specs():
    from types import SimpleNamespace
    workbench = RepairWorkbench()
    workbench._settings = SimpleNamespace(migration_agent_multi_target_limit=3)
    registry = _registry(workbench)
    targets = ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES', 'DB.TGT.CALLS']
    repair(registry, targets, {'HOUSEHOLD': ['DB.SRC.CHOSEN']})
    workbench.prepared.clear()
    repair(registry, ['DB.TGT.NOTES'], {'NOTES': ['DB.SRC.NOTES']})
    assert [target for target, sources in workbench.prepared] == ['DB.TGT.NOTES']
    assert [item['status'] for item in registry._multi_target_outcome['targets']] == ['ready', 'ready', 'needs_research']
    before = deepcopy(registry.prepared_plan_candidate)
    result = repair(registry, ['DB.TGT.EXTRA'], {})
    assert result['error_code'] == 'multi_target_limit'
    assert registry.prepared_plan_candidate == before


@pytest.mark.parametrize('label', ['NOTES', 'TGT.NOTES'])
def test_later_verified_qualification_reconciles_pending_alias_after_restart(label):
    registry = _registry(RepairWorkbench())
    registry._knowledge = Knowledge()
    context = registry._context_provider()
    registry._context_provider = lambda: {**context, 'prompt': f'Target tables: HOUSEHOLD, {label}, CALLS'}
    repair(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.CALLS'],
           {'HOUSEHOLD': ['DB.SRC.CHOSEN'], 'CALLS': ['DB.SRC.CALLS']})
    assert registry._multi_target_outcome['requested_targets'] == ['DB.TGT.HOUSEHOLD', label, 'DB.TGT.CALLS']
    after = restart(registry, RepairWorkbench())
    result = repair(after, ['DB.TGT.NOTES'], {'NOTES': ['DB.SRC.NOTES']})
    targets = ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES', 'DB.TGT.CALLS']
    assert after._multi_target_outcome['requested_targets'] == targets
    assert [item['target_table'] for item in after._multi_target_outcome['targets']] == targets
    assert result['data']['needs_research'] == []
    assert result['metrics']['target_count'] == 3
    assert [item['target_table'] for item in after.validated_supervisor_plan['mapping_specs']] == targets
    assert restart(after, RepairWorkbench())._multi_target_outcome['requested_targets'] == targets


def test_ambiguous_leaf_alias_is_not_collapsed_to_a_distinct_qualified_target():
    registry = _registry(RepairWorkbench())
    registry._multi_target_active = True
    registry._multi_target_outcome = {'requested_targets': ['NOTES', 'DB.TGT.NOTES', 'DB.OTHER.NOTES'],
        'targets': [{'target_table': target, 'status': 'pending'}
                    for target in ['NOTES', 'DB.TGT.NOTES', 'DB.OTHER.NOTES']]}
    repair(registry, ['DB.TGT.NOTES'], {'NOTES': ['DB.SRC.NOTES']})
    assert registry._multi_target_outcome['requested_targets'] == ['NOTES', 'DB.TGT.NOTES', 'DB.OTHER.NOTES']
    assert registry._multi_target_outcome['targets'][0]['status'] == 'pending'


def test_quoted_alias_reconciliation_preserves_identifier_case_and_request_order():
    target = 'DB.TGT."Notes.Mixed"'
    workbench = RepairWorkbench()
    workbench.columns = {**workbench.columns, target: ['BODY']}
    registry = _registry(workbench)
    registry._multi_target_active = True
    registry._multi_target_outcome = {'requested_targets': ['"Notes.Mixed"', 'DB.TGT.CALLS', '"notes.mixed"'],
        'targets': [{'target_table': label, 'status': 'pending'}
                    for label in ['"Notes.Mixed"', 'DB.TGT.CALLS', '"notes.mixed"']]}
    repair(registry, [target], {})
    assert registry._multi_target_outcome['requested_targets'] == [target, 'DB.TGT.CALLS', '"notes.mixed"']


def test_unverified_qualified_target_does_not_erase_pending_alias():
    class Missing(RepairWorkbench):
        def inspect_table_contract(self, table):
            if table == 'DB.TGT.NOTES':
                return ToolResult(status='failed', summary='Unavailable')
            return super().inspect_table_contract(table)
    registry = _registry(Missing())
    context = registry._context_provider()
    registry._context_provider = lambda: {**context, 'prompt': 'Target tables: HOUSEHOLD, NOTES'}
    repair(registry, ['DB.TGT.HOUSEHOLD', 'DB.TGT.NOTES'], {'HOUSEHOLD': ['DB.SRC.CHOSEN']})
    assert 'NOTES' in registry._multi_target_outcome['requested_targets']


def test_recovery_is_target_specific_bounded_and_not_renewed_by_global_noise():
    registry = scoped_registry()
    registry._source_resolution = {'resolution': 'resolved', 'recommended_scope': {'database': 'DB', 'schema': 'SCH_FT_PITT_SOURCE'}}
    registry._multi_target_outcome = {'requested_targets': ['DB.TGT.A', 'DB.TGT.B'], 'targets': [
        {'target_table': 'DB.TGT.A', 'status': 'ready'}, {'target_table': 'DB.TGT.B', 'status': 'needs_research'}]}
    sources = [f'DB.SCH_FT_PITT_SOURCE.S{index}' for index in range(3)]
    registry._proposed_graphs = {'DB.TGT.B': [sources]}
    host = runtime(registry)
    assert 'DB.TGT.B' in host._begin_resolved_scope_preparation()
    registry._inspected_contracts.add('DB.UNRELATED.NOISE')
    assert host._begin_resolved_scope_preparation() is None
    for source in sources[:2]:
        registry._inspected_contracts.add(source)
        assert host._begin_resolved_scope_preparation()
    registry._inspected_contracts.add(sources[2])
    assert host._begin_resolved_scope_preparation() is None
    assert len(registry._recovery_state['target_preparation_prerequisites']['DB.TGT.B']) == 3
    assert 'DB.TGT.A' not in registry._recovery_state['target_preparation_prerequisites']
    registry._knowledge = Knowledge()
    registry._save_discovery_state()
    restored = scoped_registry()
    restored._knowledge = Knowledge()
    restored._knowledge.hydrate(list(registry._knowledge.saved.values()))
    restored._restore_discovery_state()
    restored._multi_target_outcome = deepcopy(registry._multi_target_outcome)
    restored._inspected_contracts = set(registry._inspected_contracts)
    assert runtime(restored)._begin_resolved_scope_preparation() is None
