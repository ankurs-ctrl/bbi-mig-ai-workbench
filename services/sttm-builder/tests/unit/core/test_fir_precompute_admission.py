"""Actual precompute handlers and runner relational dependencies, offline only."""
import io
import json
import re

import pytest
from snowflake.connector.util_text import split_statements

from test_fir_outcome_lifecycle import (
    ROOT, NATIVE, PROCEDURES, Row, ToolSession, database, embedded, evidence,
    outcome, query, translated,
)


def seed(db, identifier='one', kind='new_inference'):
    record, context, evidence_id = 'f_' + identifier, 'prectx_' + identifier, 'e_' + identifier
    snapshot = dict(kind='semantic_precomputation', inference_ready=True,
                    readable_evidence_ids=['readable'], semantic_context=[dict(
                        fqn='D.S.T', view_id='version1', table_semantic_view={'meaning': 'pinned'}, column_semantics=[])])
    payload = json.dumps(snapshot)
    db.execute('INSERT INTO TBL_FIR_PRECOMPUTE_CONTEXTS VALUES (?,?,?,?,?,?,?,?,?,?)',
        (identifier, record, evidence_id, context, 'hash', payload, 'ready', 0, identifier, None))
    db.execute('INSERT INTO TBL_AGENT_FIR_360 (FIR_RECORD_ID,PROJECT_ID,STTM_ID,FEEDBACK_PAYLOAD,PROCESSING_STAGE,CREATED_AT,EVIDENCE_CONTEXT_ID,CONTEXT_KEY,FIR_RECORD_KEY,SOURCE_EVENT_TYPE) VALUES (?,?,?,?,?,?,?,?,?,?)',
        (record, None, None, payload, 'pending', '2000-01-01', evidence_id, context, record, 'semantic.precomputed'))
    db.execute('INSERT INTO TBL_FIR_CONTEXT_EVIDENCE VALUES (?,?,?,?,?,?,?)',
        (evidence_id, 'ready', None, payload, None, context, 'hash'))
    scope = dict(scope_kind='semantic_precomputation', precompute_id=identifier, context_key=context, semantic_hash='hash')
    return record, context, scope


def admit(db, record, scope):
    db.execute('INSERT INTO TBL_FIR_AGENT_BUDGET_LEDGER VALUES (?,?,?,?,?,?,?)',
        (scope['precompute_id'], 'running', '2000-01-02', None, '2999-01-01', json.dumps(scope), '{}'))
    section = NATIVE.split('INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_PRECOMPUTE_RUN_EVIDENCE', 1)[1]
    select = 'SELECT :v_run_id' + section.split('SELECT :v_run_id', 1)[1].split(';', 1)[0]
    rows = db.execute(translated(select, v_run_id=scope['precompute_id'], v_precompute=scope['precompute_id'],
        v_context=scope['context_key'], v_semantic_hash=scope['semantic_hash'])).fetchall()
    for row in rows:
        db.execute('INSERT INTO TBL_FIR_PRECOMPUTE_RUN_EVIDENCE VALUES (?,?,?,?,?,?,?)', (*row, '2000-01-02'))
    return rows


def persist(db, record, scope, kind):
    run = scope['precompute_id']
    db.execute('INSERT INTO TBL_FIR_RUN_OUTCOMES VALUES (?,?,?,?,?,?)',
               (run, record, kind, record, '{}', '2000-01-03'))
    if kind == 'new_inference':
        db.execute('INSERT INTO TBL_WORKBENCH_INFERENCES VALUES (?,?,?,?,?,?,?)',
            (record, record, None, 'active', '2000-01-02', json.dumps(dict(fir_run_id=run, fir_record_id=record)), scope['context_key']))
    else:
        db.execute('INSERT INTO TBL_FIR_AGENT_RECOMMENDATIONS VALUES (?,?,?,?,?,?,?,?)',
            (record, record, '[]', json.dumps(dict(fir_run_id=run, precompute_id=run, semantic_hash='hash')),
             'draft', '2000-01-02', record, scope['context_key']))
        db.execute('INSERT INTO TBL_SEMANTIC_BUNDLE_VERSIONS VALUES (?,?,?,?,?,?,?)',
            (record, None, None, None, 'draft', scope['context_key'], 'hash'))


@pytest.mark.parametrize('kind', ['new_inference', 'curation_draft'])
def test_runner_admits_and_verifies_global_learning_without_synthetic_project(database, kind):
    record, context, scope = seed(database)
    assert len(admit(database, record, scope)) == 1
    persist(database, record, scope, kind)
    rows = database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()
    assert len(rows) == 1 and rows[0]['PROJECT_ID'] is None and rows[0]['OUTCOME_KIND'] == kind
    database.execute("UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET STATUS='success',COMPLETED_AT='2000-01-04'")
    assert not database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE').fetchall()
    assert len(database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()) == 1


@pytest.mark.parametrize('field', ['context_key', 'semantic_hash', 'precompute_id', 'scope_kind', 'project_id'])
def test_wrong_ledger_identity_cannot_read_or_verify(database, field):
    record, context, scope = seed(database)
    admit(database, record, scope)
    persist(database, record, scope, 'new_inference')
    scope[field] = 'wrong'
    database.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET WORK_SCOPE=?', (json.dumps(scope),))
    assert not database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE').fetchall()
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()


@pytest.mark.parametrize('mutation', [
    "UPDATE TBL_FIR_CONTEXT_EVIDENCE SET SEMANTIC_HASH='other'",
    "UPDATE TBL_FIR_CONTEXT_EVIDENCE SET EVIDENCE_STATUS='pending'",
    "UPDATE TBL_FIR_CONTEXT_EVIDENCE SET EVIDENCE_PAYLOAD='{}'",
    "UPDATE TBL_AGENT_FIR_360 SET PROJECT_ID='project'",
    "UPDATE TBL_AGENT_FIR_360 SET SOURCE_EVENT_TYPE='implicit'",
    "UPDATE TBL_FIR_PRECOMPUTE_CONTEXTS SET CONTEXT_KEY='wrong'",
    "UPDATE TBL_FIR_PRECOMPUTE_CONTEXTS SET SEMANTIC_SNAPSHOT='{}'",
    "DELETE FROM TBL_FIR_PRECOMPUTE_CONTEXTS",
    "UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET EXPIRES_AT='2000-01-01'",
    "UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET STATUS='cancelled'",
])
def test_untrusted_unready_rebound_or_expired_context_is_not_active(database, mutation):
    record, context, scope = seed(database)
    admit(database, record, scope)
    database.execute(mutation)
    assert not database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE').fetchall()


def test_null_project_legacy_evidence_is_not_global_admission(database):
    evidence(database)
    outcome(database)
    database.execute('UPDATE TBL_AGENT_FIR_360 SET PROJECT_ID=NULL')
    database.execute('UPDATE TBL_FIR_RUN_EVIDENCE SET PROJECT_ID=NULL')
    assert not database.execute('SELECT * FROM VW_FIR_SCOPED_EVIDENCE').fetchall()


class DispatchSession:
    """Execute actual runner admission/view SQL; mock only scripting/Cortex boundary."""
    def __init__(self, db, kind='new_inference', mode='ok'):
        self.db, self.kind, self.mode = db, kind, mode
        self.calls = []

    def sql(self, sql, params=None):
        params = params or []
        compact = ' '.join(sql.split())
        assert sql.count('?') == len(params)
        if compact.startswith('UPDATE'):
            complete, receipt, identifier = params
            self.db.execute('''UPDATE TBL_FIR_PRECOMPUTE_CONTEXTS SET STATUS=CASE WHEN ? OR STATUS='completed' THEN 'completed'
                WHEN ATTEMPT_COUNT>=3 THEN 'exhausted' ELSE 'ready' END,LAST_RESULT=? WHERE PRECOMPUTE_ID=?''', params)
            return query([])
        return query([Row(dict(row)) for row in self.db.execute(translated(sql), params)])

    def call(self, name, payload):
        assert name.endswith('.SP_FIR_RUN_AGENT_NATIVE')
        self.calls.append(payload)
        scope = payload['precomputation_context']
        record = self.db.execute('SELECT FIR_RECORD_ID FROM TBL_FIR_PRECOMPUTE_CONTEXTS WHERE PRECOMPUTE_ID=?', (scope['precompute_id'],)).fetchone()[0]
        # Unique invocation identity per retry; admission query uses supplied run id.
        self.db.execute('DELETE FROM TBL_FIR_AGENT_BUDGET_LEDGER WHERE RUN_ID=?', (scope['precompute_id'],))
        self.db.execute('DELETE FROM TBL_FIR_PRECOMPUTE_RUN_EVIDENCE WHERE RUN_ID=?', (scope['precompute_id'],))
        if admit(self.db, record, scope):
            self.db.execute('UPDATE TBL_FIR_PRECOMPUTE_CONTEXTS SET ATTEMPT_COUNT=ATTEMPT_COUNT+1 WHERE PRECOMPUTE_ID=?', (scope['precompute_id'],))
            if self.mode == 'ok':
                persist(self.db, record, scope, self.kind)
        self.db.execute("UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET STATUS='success',COMPLETED_AT='2000-01-04'")
        return dict(status='success', persisted_agent_outcomes_verified=True, scope_complete=self.mode != 'partial',
                    total_evidence_count=0 if self.mode == 'zero' else 1,
                    verified_evidence_count=1, remaining_evidence_count=0)


@pytest.mark.parametrize('kind', ['new_inference', 'curation_draft'])
def test_actual_precompute_continues_batch_plus_one_and_deduplicates(database, kind):
    for index in range(11):
        seed(database, str(index))
    session = DispatchSession(database, kind)
    handler = embedded('sp-fir-precompute-permutations.sql')['precompute_permutations']
    first = handler(session, {'dispatch_only': True})
    assert first['status'] == 'scope_pending' and first['remaining_evidence_count'] == 1
    second = handler(session, {'dispatch_only': True})
    assert second['status'] == 'success' and len(session.calls) == 11
    handler(session, {'dispatch_only': True})
    assert len(session.calls) == 11


@pytest.mark.parametrize('mode', ['zero', 'partial', 'no_receipt'])
def test_successful_call_without_full_persisted_outcome_is_bounded_not_complete(database, mode):
    seed(database)
    session = DispatchSession(database, mode=mode)
    handler = embedded('sp-fir-precompute-permutations.sql')['precompute_permutations']
    for _ in range(6):
        assert handler(session, {'dispatch_only': True})['scope_complete'] is False
    assert len(session.calls) == 3
    assert database.execute('SELECT STATUS FROM TBL_FIR_PRECOMPUTE_CONTEXTS').fetchone()[0] == 'exhausted'


def test_empty_inventory_never_completes(database):
    result = embedded('sp-fir-precompute-permutations.sql')['precompute_permutations'](DispatchSession(database), {'dispatch_only': True})
    assert result['scope_complete'] is False


def test_semantic_tool_reads_pinned_version_not_live_registry(database):
    record, context, scope = seed(database)
    admit(database, record, scope)
    class Session:
        def sql(self, sql, params=None):
            assert '__SEMANTIC_' not in sql
            return query([Row(dict(row)) for row in database.execute(translated(sql), params)])
    # The tool's joined read includes these columns.
    database.execute('ALTER TABLE TBL_FIR_CONTEXT_EVIDENCE ADD COLUMN SOURCE_TABLES')
    database.execute('ALTER TABLE TBL_FIR_CONTEXT_EVIDENCE ADD COLUMN TARGET_TABLE')
    handler = embedded('sp-fir-read-semantic-evidence.sql')['read_semantic_evidence']
    result = handler(Session(), 'D.S.T', fir_run_id='one')
    assert result['semantic_version_id'] == 'version1' and result['pinned'] is True
    assert handler(Session(), 'D.S.OTHER', fir_run_id='one')['status'] == 'rejected'


def test_exact_relationship_resolution_and_versioned_identity():
    module = embedded('sp-fir-precompute-permutations.sql')
    tables = {'D.S.A': {'relationships': [{'related_table': 'B', 'confidence': 'HIGH'}]},
              'OTHER.S.B': {'relationships': []}}
    variants = module['_variants'](tables)
    assert not any(len(item['source_tables']) > 1 for item in variants)
    assert module['_hash']({'view_id': 'v1'}) != module['_hash']({'view_id': 'v2'})


@pytest.mark.parametrize('opts', [{'semantic_views_namespace': 'OTHER.S'}, {'project_id': None}, {'precompute_id': 'fake'}])
def test_discovery_rejects_caller_selected_authority(opts):
    assert embedded('sp-fir-precompute-permutations.sql')['precompute_permutations'](None, opts)['status'] == 'rejected'


class GlobalToolSession(ToolSession):
    def sql(self, sql, params=None):
        compact = ' '.join(sql.split())
        if compact.startswith('SELECT') and 'readable_evidence_ids' in sql:
            return query([Row(PRECOMPUTE_ID='one', SEMANTIC_HASH='hash', EVIDENCE_IDS=['readable'])])
        if compact.startswith('SELECT') and 'TBL_AGENT_FIR_360' in sql:
            return query([Row(FIR_RECORD_ID='f0', CONTEXT_KEY='prectx_one', FIR_RECORD_KEY='key',
                             PROJECT_ID=None, MILESTONE='selection_changed', SOURCE_TABLES=['D.S.T'],
                             TARGET_TABLE=None, DERIVED_SOURCE_IDS=[])])
        return super().sql(sql, params)


@pytest.mark.parametrize('kind', ['inference', 'recommendation'])
@pytest.mark.parametrize('evidence_ids', ['["readable"]', '[]', '["foreign"]'])
def test_actual_global_storage_requires_pinned_evidence_and_persists_real_null_project(kind, evidence_ids):
    session = GlobalToolSession()
    if kind == 'inference':
        result = embedded('sp-fir-store-inference.sql')['store_inference'](
            session, 'f0', 'rule', 'meaning', '{}', .8, 'notes', fir_run_id='run', evidence_ids=evidence_ids)
    else:
        result = embedded('sp-fir-store-recommendation.sql')['store_recommendation'](
            session, 'f0', 'agent', 'trigger', 'rule', 1, '{}', .8, 'notes', fir_run_id='run', evidence_ids=evidence_ids)
    assert result['status'] == ('success' if evidence_ids == '["readable"]' else 'rejected')
    if result['status'] == 'success' and kind == 'recommendation':
        inserts = [(sql, params) for sql, params in session.writes if 'INSERT INTO' in sql and 'TBL_FIR_AGENT_RECOMMENDATIONS' in sql]
        assert json.loads(inserts[0][1][7]) == []
        assert inserts[0][1][21] == 'draft'
        assert inserts[0][1][26] == 'prectx_one'
    if result['status'] == 'success' and kind == 'inference':
        assert any('(SELECT PROJECT_ID FROM' in sql for sql, _ in session.writes)


class DiscoverySession:
    def __init__(self, fail=False):
        self.commands = []
        self.identities = set()
        self.fail = fail

    def sql(self, sql, params=None):
        compact = ' '.join(sql.split())
        params = params or []
        assert sql.count('?') == len(params)
        self.commands.append((compact, params))
        if 'UPDATE' in compact and 'TBL_FIR_AGENT_ADMISSION' in sql:
            return query([(1,)])
        if compact.startswith('SELECT FIR_RECORD_ID') and 'VW_FIR_PRECOMPUTE_ELIGIBLE' in sql:
            return query([Row(FIR_RECORD_ID='prepared')])
        if compact.startswith('SELECT PRECOMPUTE_ID'):
            return query([Row(PRECOMPUTE_ID=params[0])] if params[0] in self.identities else [])
        if compact.startswith('INSERT INTO') and 'TBL_FIR_PRECOMPUTE_CONTEXTS' in sql:
            if self.fail:
                raise RuntimeError('storage failure')
            self.identities.add(params[0])
        return query([])


@pytest.fixture(params=[False, True], ids=['variant', 'json'])
def producer_constraint_session(request):
    class ProducerSession(DiscoverySession):
        def __init__(self, confidence):
            super().__init__()
            # semantic-model-v2-procedures.sql emits strings alongside FK objects.
            self.semantic = {
                'semantic_model': {'attributes': [
                    {'name': 'ID', 'constraints': ['PRIMARY_KEY', 'NOT_NULL']},
                    {'name': 'B_ID', 'constraints': ['PRIMARY_KEY', 'NOT_NULL', {
                        'type': 'FOREIGN_KEY', 'confidence': confidence,
                        'references': {'table': 'B', 'column': 'ID'},
                    }]},
                ]},
            }

        def sql(self, sql, params=None):
            result = super().sql(sql, params)
            if '__SEMANTIC_TABLE_VIEWS_OBJECT__' in sql:
                target = {'semantic_model': {'attributes': [
                    {'name': 'ID', 'constraints': ['PRIMARY_KEY', 'NOT_NULL']},
                ]}}
                return query([Row(
                    VIEW_ID='version_' + name, FQN='D.S.' + name,
                    DATABASE_NAME='D', SCHEMA_NAME='S', TABLE_NAME=name,
                    GENERATED_AT='now', COLUMN_COUNT=len(semantic['semantic_model']['attributes']),
                    SEMANTIC_VIEW=json.dumps(semantic) if request.param else semantic,
                ) for name, semantic in [('A', self.semantic), ('B', target)]])
            if '__SEMANTIC_COLUMN_VIEWS_OBJECT__' in sql:
                assert 'TABLE_VIEW_ID=?' in sql
                assert params in [['D', 'S', 'A', 'version_A'], ['D', 'S', 'B', 'version_B']]
                names = ['ID', 'B_ID'] if params[2] == 'A' else ['ID']
                return query([Row(COLUMN_NAME=name, TABLE_VIEW_ID=params[-1]) for name in names])
            if 'TBL_FIR_INFERENCE_GOALS' in sql:
                return query([Row(GOAL_ID='Q1')])
            if sql.startswith('SELECT COUNT(*) AS TOTAL'):
                return query([Row(TOTAL=len(self.identities), REMAINING=len(self.identities))])
            return result

        def call(self, *args):
            pytest.fail('No pending dispatch rows were supplied')

    return ProducerSession


@pytest.mark.parametrize('confidence', ['HIGH', 'MEDIUM'])
def test_discovery_preserves_fk_amid_producer_string_constraints(producer_constraint_session, confidence):
    module = embedded('sp-fir-precompute-permutations.sql')
    session = producer_constraint_session(confidence)
    tables = module['_get_all_semantic_views_with_relationships'](session, 'META')
    source = tables['D.S.A']
    assert source['relationships'] == [{'related_table': 'B', 'confidence': confidence}]
    assert source['table_semantic_view'] == session.semantic
    assert source['view_id'] == 'version_A'
    assert {column['COLUMN_NAME'] for column in source['column_semantics']} == {'ID', 'B_ID'}
    assert all(column['TABLE_VIEW_ID'] == 'version_A' for column in source['column_semantics'])
    assert tables['D.S.B']['relationships'] == []
    pairs = [item for item in module['_variants'](tables) if len(item['source_tables']) == 2]
    assert {item['milestone'] for item in pairs} == {
        'source_set_completed', 'join_completed', 'source_query_review',
    }
    assert all(item['source_tables'] == ['D.S.A', 'D.S.B'] for item in pairs)


@pytest.mark.parametrize('confidence', ['HIGH', 'MEDIUM'])
def test_full_handler_persists_producer_constraints_and_fk_contexts(producer_constraint_session, confidence):
    session = producer_constraint_session(confidence)
    result = embedded('sp-fir-precompute-permutations.sql')['precompute_permutations'](session)
    assert result['status'] == 'scope_pending'
    assert result['total_evidence_count'] == result['remaining_evidence_count'] == 14
    statements = [sql for sql, _ in session.commands]
    assert statements[0] == 'BEGIN TRANSACTION'
    assert statements.count('COMMIT') == 1 and 'ROLLBACK' not in statements
    assert sum('TBL_FIR_STREAM_DRAIN' in sql for sql in statements) == 3
    dispatch = next(index for index, sql in enumerate(statements) if sql.startswith('SELECT p.*'))
    assert statements.index('COMMIT') < dispatch
    snapshots = [json.loads(params[-1]) for sql, params in session.commands
                 if sql.startswith('INSERT INTO') and 'TBL_FIR_PRECOMPUTE_CONTEXTS' in sql]
    assert len(snapshots) == 14
    paired = [snapshot for snapshot in snapshots
              if snapshot['identity']['source_tables'] == ['D.S.A', 'D.S.B']]
    assert {snapshot['identity']['milestone'] for snapshot in paired} == {
        'source_set_completed', 'join_completed', 'source_query_review',
    }
    directional = [snapshot['identity'] for snapshot in snapshots
                   if snapshot['identity']['source_tables'] == ['D.S.A']
                   and snapshot['identity']['target_fqn'] == 'D.S.B']
    assert {identity['milestone'] for identity in directional} == {
        'target_selected', 'derived_source_planning', 'before_auto_map',
    }
    for snapshot in snapshots:
        for table in snapshot['semantic_context']:
            assert len(table['column_semantics']) == (2 if table['fqn'] == 'D.S.A' else 1)
            assert all(column['TABLE_VIEW_ID'] == table['view_id'] for column in table['column_semantics'])
            if table['fqn'] == 'D.S.A':
                assert table['table_semantic_view'] == session.semantic
                assert table['relationships'] == [{'related_table': 'B', 'confidence': confidence}]


def test_actual_discovery_commits_ready_context_before_dispatch_and_retries_idempotently():
    module = embedded('sp-fir-precompute-permutations.sql')
    session = DiscoverySession()
    variant = module['_context_variant'](['D.S.T'])
    semantic = [dict(fqn='D.S.T', view_id='version1')]
    attach = module['_attach_precompute_lineage']
    attach(session, 'META', variant, semantic, [{'goal': 'Q1'}])
    first = len([sql for sql, _ in session.commands if sql.startswith('INSERT')])
    attach(session, 'META', variant, semantic, [{'goal': 'Q1'}])
    assert len([sql for sql, _ in session.commands if sql.startswith('INSERT')]) == first
    context_insert = next(params for sql, params in session.commands if 'INSERT INTO META.TBL_FIR_CONTEXT_EVIDENCE' in sql)
    assert json.loads(context_insert[-1])['inference_ready'] is True
    assert all('TBL_WORKBENCH_CLIENT_SQL_ASSETS' not in sql for sql, _ in session.commands)
    assert session.commands[-1][0] == 'COMMIT'
    broken = DiscoverySession(fail=True)
    with pytest.raises(RuntimeError, match='storage failure'):
        attach(broken, 'META', variant, semantic, [{'goal': 'Q1'}])
    assert broken.commands[-1][0] == 'ROLLBACK'


def test_discovery_full_handler_orders_inventory_drain_and_dispatch(monkeypatch):
    module = embedded('sp-fir-precompute-permutations.sql')
    events = []
    monkeypatch.setitem(module, '_get_all_semantic_views_with_relationships', lambda *args: {'D.S.T': {'relationships': []}})
    monkeypatch.setitem(module, '_rows', lambda *args: [{'goal': 'Q1'}])
    monkeypatch.setitem(module, '_attach_precompute_lineage', lambda *args, **kwargs: events.append('ready'))
    monkeypatch.setitem(module, '_consume_precompute_streams', lambda *args: events.append('drain'))
    monkeypatch.setitem(module, '_dispatch', lambda *args: events.append('dispatch') or {})
    class Session:
        def sql(self, statement):
            events.append(statement)
            return query([])
    module['precompute_permutations'](Session())
    assert events[:2] == ['BEGIN TRANSACTION','drain']
    assert events[-2:] == ['COMMIT', 'dispatch'] and 'ready' in events
    events.clear()
    module['precompute_permutations'](Session(), {'discovery_only': True})
    assert events[-1] == 'COMMIT' and 'dispatch' not in events


def test_agent_spec_and_grants_match_all_six_actual_tool_signatures():
    import yaml
    spec = yaml.safe_load((ROOT / 'infra/snowflake/agents/agent_spec_fir_system.yaml').read_text(encoding='utf-8'))
    grants = (ROOT / 'infra/snowflake/fir_system/grants/fir_grants.sql').read_text()
    custom = [tool['tool_spec'] for tool in spec['tools'] if tool['tool_spec']['type'] == 'generic']
    assert len(custom) == 6
    for tool in custom:
        resource = spec['tool_resources'][tool['name']]
        name = resource['identifier'].split('.')[-1]
        file = next(path for path in PROCEDURES.glob('*.sql') if f'PROCEDURE __STTM_METADATA_NAMESPACE__.{name}(' in path.read_text(encoding='utf-8'))
        definition = re.search(r'CREATE OR REPLACE PROCEDURE[^\n]*\((.*?)\)\s*RETURNS', file.read_text(encoding='utf-8'), re.S)[1]
        params = re.findall(r'"?(\w+)"?\s+(VARCHAR|INTEGER|FLOAT|VARIANT)', definition)
        properties = tool['input_schema']['properties']
        assert {key.lower() for key, _ in params} == {key.lower() for key in properties}
        assert 'fir_run_id' in {key.lower() for key in tool['input_schema']['required']}
        signature = name + '(' + ', '.join(dtype for _, dtype in params) + ')'
        assert signature in grants


@pytest.mark.parametrize('kind', ['new_inference','curation_draft'])
@pytest.mark.parametrize('mutation', ['object_project','object_context','object_provenance','receipt_late'])
def test_global_outcome_cannot_borrow_project_or_context_objects(database, kind, mutation):
    record, context, scope = seed(database)
    admit(database, record, scope)
    persist(database, record, scope, kind)
    table = 'TBL_WORKBENCH_INFERENCES' if kind == 'new_inference' else 'TBL_FIR_AGENT_RECOMMENDATIONS'
    if mutation == 'object_project':
        database.execute(f"UPDATE {table} SET " + ("PROJECT_ID='p'" if kind == 'new_inference' else "APPLICABLE_PROJECTS='[\"p\"]'"))
    elif mutation == 'object_context':
        database.execute(f"UPDATE {table} SET CONTEXT_KEY='other'")
    elif mutation == 'object_provenance':
        database.execute(f"UPDATE {table} SET " + ("PROVENANCE='{}'" if kind == 'new_inference' else "AGENT_PAYLOAD='{}'"))
    else:
        database.execute("UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET COMPLETED_AT='2000-01-02'")
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()


def test_no_change_requires_exact_precompute_inference(database):
    record, context, scope = seed(database)
    admit(database, record, scope)
    persist(database, record, scope, 'new_inference')
    database.execute("UPDATE TBL_WORKBENCH_INFERENCES SET CREATED_AT='2000-01-01'")
    text = (PROCEDURES / 'sp-fir-record-no-change.sql').read_text()
    select = 'SELECT COUNT(*)' + text.split('SELECT COUNT(*)', 1)[1].split(';', 1)[0]
    sql = translated(select.replace('INTO :matched', ''), FIR_RUN_ID='one', FIR_RECORD_ID=record, INFERENCE_ID=record)
    assert database.execute(sql).fetchone()[0] == 1
    database.execute("UPDATE TBL_WORKBENCH_INFERENCES SET PROJECT_ID='p'")
    assert database.execute(sql).fetchone()[0] == 0


def test_pending_manifest_never_includes_project_prior_or_full_semantics():
    compact = embedded('sp-fir-read-pending-records.sql')['_compact_evidence']
    result = compact(dict(kind='semantic_precomputation', prior_inferences=[{'PROJECT_ID': 'p'}],
                         semantic_context=[{'fqn':'D.S.T','view_id':'v1','column_semantics':['private']}]))
    assert result['prior_inferences'] == []
    assert result['semantic_context'] == [dict(fqn='D.S.T',view_id='v1',details_available_via='ReadSemanticEvidence')]


def test_standalone_preflight_fails_before_any_ddl():
    from scripts.deploy_fir_agent import check_prerequisites
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, sql):
            assert sql.startswith('SELECT')
            raise RuntimeError('missing prerequisite')
    class Connection:
        def cursor(self): return Cursor()
    with pytest.raises(RuntimeError, match='missing prerequisite'):
        check_prerequisites(Connection(),'DB.SCH','WH',{})


@pytest.mark.parametrize('kind', ['inference','recommendation','pending','documents','semantic','no_change'])
@pytest.mark.parametrize('state', ['expired','cancelled'])
def test_all_six_global_tools_keep_expiry_and_terminal_guards(database, kind, state):
    from test_fir_scope_freshness import GuardSession, invoke, invalidate
    record, context, scope = seed(database, 'run')
    admit(database, record, scope)
    invalidate(database, state)
    if kind == 'no_change':
        text = (PROCEDURES / 'sp-fir-record-no-change.sql').read_text()
        select = 'SELECT COUNT(*)' + text.split('SELECT COUNT(*)', 1)[1].split(';', 1)[0]
        assert database.execute(translated(select.replace('INTO :matched',''),
            FIR_RUN_ID='run',FIR_RECORD_ID=record,INFERENCE_ID='missing')).fetchone()[0] == 0
    else:
        assert invoke(kind, GuardSession(database))['status'] == 'rejected'


@pytest.mark.parametrize('skip_procedures,skip_agent', [(False,False),(True,False),(False,True)])
def test_actual_standalone_dry_run_packages_dependencies_and_narrow_grants(monkeypatch, capsys, skip_procedures, skip_agent):
    from types import SimpleNamespace
    from scripts import deploy_fir_agent as deploy
    spec_path = 'infra/snowflake/agents/agent_spec_fir_system.yaml'
    monkeypatch.setattr(deploy, 'parse_args', lambda: SimpleNamespace(env_file=spec_path,spec_file=spec_path,
        skip_procedures=skip_procedures,skip_agent=skip_agent,dry_run=True))
    monkeypatch.setattr(deploy, 'load_env_file', lambda _: dict(SNOWFLAKE_DATABASE='TEST',SNOWFLAKE_SCHEMA='META',
        SNOWFLAKE_WAREHOUSE='WH',SNOWFLAKE_ROLE='OWNER',SNOWFLAKE_SEMANTIC_VIEWS_DATABASE='SEM',
        SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA='REG'))
    monkeypatch.setattr(deploy.snowflake.connector, 'connect', lambda **kwargs: pytest.fail('Dry run connected'))
    deploy.main()
    output = capsys.readouterr().out
    assert '__STTM_METADATA_NAMESPACE__' not in output and '__SEMANTIC_' not in output
    assert 'RESUME;' not in output and 'ON ACCOUNT' not in output and 'TO ROLE PUBLIC' not in output
    if not skip_procedures:
        assert output.index('CREATE OR REPLACE VIEW TEST.META.VW_FIR_PRECOMPUTE_ELIGIBLE') < output.index('CREATE OR REPLACE PROCEDURE TEST.META.SP_FIR_STORE_INFERENCE')
        assert 'CREATE OR REPLACE PROCEDURE TEST.META.SP_FIR_ENRICH_CONTEXT' in output
        assert 'CREATE OR REPLACE PROCEDURE TEST.META.SP_FIR_STREAM_KEEPALIVE' in output
        assert output.index('GRANT USAGE ON PROCEDURE') > output.index('CREATE OR REPLACE PROCEDURE TEST.META.SP_FIR_PRECOMPUTE_PERMUTATIONS')


def test_deployment_contract_and_entrypoints_offline():
    from scripts import bootstrap_sttm_metadata_infra as bootstrap
    from scripts import deploy_fir_agent as standalone
    assert bootstrap.ROOT_DIR == ROOT
    assert standalone.PROJECT_ROOT == ROOT
    for name in ('sp-fir-precompute-permutations.sql', 'sp-fir-precompute-from-semantic-view.sql',
                 'sp-fir-read-semantic-evidence.sql', 'sp-fir-store-inference.sql', 'sp-fir-store-recommendation.sql'):
        text = (PROCEDURES / name).read_text(encoding='utf-8')
        rendered = standalone.render_sql(text, 'TEST.META', 'WH', {
            'SNOWFLAKE_SEMANTIC_VIEWS_DATABASE': 'SEM', 'SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA': 'REG'})
        assert not re.search(r'__[A-Z_]+__', rendered)
        compile(rendered.split('$$', 2)[1], name, 'exec')
    tasks = (ROOT / 'infra/snowflake/fir_system/tasks/fir_tasks.sql').read_text()
    statements = list(split_statements(io.StringIO(tasks)))
    precompute = [sql for sql, _ in statements if 'CREATE OR REPLACE TASK' in sql and '.TSK_FIR_SEMANTIC_PRECOMPUTE\n' in sql]
    assert len(precompute) == 1 and 'INTO :result' in precompute[0] and 'RAISE precompute_failed' in precompute[0]
    bridge = (PROCEDURES / 'sp-fir-invoke-agent.sql').read_text()
    assert 'SP_FIR_RUN_AGENT_NATIVE(:TASK_PAYLOAD)' in bridge and 'send_snow_api_request' not in bridge
    assert 'send_snow_api_request' not in (PROCEDURES / 'sp-fir-precompute-permutations.sql').read_text()
    paths = list(bootstrap.FIR_SQL_FILES)
    assert paths.index(PROCEDURES / 'sp-fir-run-agent-native.sql') < paths.index(PROCEDURES / 'sp-fir-read-documents.sql')
