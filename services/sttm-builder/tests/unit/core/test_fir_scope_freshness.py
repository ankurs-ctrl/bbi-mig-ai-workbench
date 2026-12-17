"""Task4 regressions against integrated SQL and actual embedded Snowpark handlers."""
import json
import re
from unittest.mock import Mock

import pytest

from test_fir_outcome_lifecycle import (
    NATIVE, PROCEDURES, Row, ToolSession, admitted, application, database,
    embedded, evidence, invoke_tool, outcome, query, receipt, translated,
)


def active_run(db):
    evidence(db)
    outcome(db)
    scope = {'project_id': 'p', 'sql_asset_id': 'asset',
             'upload_request_id': 'upload', 'processing_generation': 'gen'}
    db.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET STATUS=?, COMPLETED_AT=NULL, EXPIRES_AT=?, WORK_SCOPE=?',
               ('running', '2999-01-01', json.dumps(scope)))
    return scope


def invalidate(db, state):
    if state == 'expired':
        db.execute("UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET EXPIRES_AT='2000-01-01'")
    elif state == 'missing_expiry':
        db.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET EXPIRES_AT=NULL')
    elif state == 'orphaned':
        db.execute('DELETE FROM TBL_FIR_AGENT_BUDGET_LEDGER')
    elif state == 'orphaned_job':
        db.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET METADATA=?',
                   (json.dumps({'learning_job_id': 'missing'}),))
    elif state == 'closed_running':
        db.execute("UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET COMPLETED_AT='2000-01-04'")
    else:
        db.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET STATUS=?', (state,))


class GuardSession(ToolSession):
    """Execute the shipped view in SQLite; mock only Snowpark/remaining storage."""
    def __init__(self, db, expire_after=None):
        super().__init__()
        self.db = db
        self.checks = 0
        self.expire_after = expire_after

    def sql(self, sql, params=None):
        compact = ' '.join(sql.split())
        if 'VW_FIR_ACTIVE_EVIDENCE' in sql and compact.startswith('SELECT'):
            self.checks += 1
            if self.expire_after and self.checks >= self.expire_after:
                invalidate(self.db, 'expired')
            allowed = [Row(dict(row)) for row in self.db.execute(
                'SELECT * FROM VW_FIR_ACTIVE_EVIDENCE WHERE RUN_ID=?', (params[-1] if 'TBL_AGENT_FIR_360' in sql else params[0],))]
            if compact.startswith('SELECT RUN_ID') or compact.startswith('SELECT * FROM'):
                return query(allowed)
            if not allowed:
                return query([])
            if 'SELECT e.SOURCE_TABLES' in compact:
                return query([Row(SOURCE_TABLES=['D.S.T'], TARGET_TABLE=None)])
        return super().sql(sql, params)


def invoke(kind, session):
    if kind in ('inference', 'recommendation'):
        return invoke_tool(kind, session)
    if kind == 'pending':
        return embedded('sp-fir-read-pending-records.sql')['read_pending_records'](session, fir_run_id='run')
    if kind == 'documents':
        return embedded('sp-fir-read-documents.sql')['read_documents'](session, asset_id='asset', fir_run_id='run')
    return embedded('sp-fir-read-semantic-evidence.sql')['read_semantic_evidence'](session, 'D.S.T', fir_run_id='run')


@pytest.mark.parametrize('state', ['expired', 'missing_expiry', 'orphaned', 'orphaned_job',
                                  'closed_running', 'success', 'failed', 'agent_error', 'cancelled', 'abandoned'])
@pytest.mark.parametrize('kind', ['inference', 'recommendation', 'pending', 'documents', 'semantic', 'no_change'])
def test_all_six_tools_reject_invalid_tokens_without_next_runner(database, state, kind):
    active_run(database)
    invalidate(database, state)
    session = GuardSession(database)
    if kind == 'no_change':
        # Execute the exact SQL procedure's authorization query (not a replica).
        text = (PROCEDURES / 'sp-fir-record-no-change.sql').read_text()
        select = 'SELECT COUNT(*)' + text.split('SELECT COUNT(*)', 1)[1].split(';', 1)[0]
        count = database.execute(translated(select.replace('INTO :matched', ''),
                                           FIR_RUN_ID='run', FIR_RECORD_ID='f0', INFERENCE_ID='f0_run')).fetchone()[0]
        assert count == 0
    else:
        assert invoke(kind, session)['status'] == 'rejected'
    assert not session.writes and not session.receipts


@pytest.mark.parametrize('column,value', [('PROJECT_ID', 'other'), ('FIR_RECORD_ID', 'spoof'),
    ('CONTEXT_KEY', 'wrong'), ('STTM_ID', 'wrong'), ('PUBLICATION_VERSION_ID', 'wrong'),
    ('UPLOAD_REQUEST_ID', 'wrong'), ('PROCESSING_GENERATION', 'wrong')])
def test_admitted_evidence_cannot_be_rebound_by_id_or_project(database, column, value):
    active_run(database)
    assert database.execute('SELECT COUNT(*) FROM VW_FIR_ACTIVE_EVIDENCE').fetchone()[0] == 1
    database.execute(f'UPDATE TBL_FIR_RUN_EVIDENCE SET {column}=?', (value,))
    assert database.execute('SELECT COUNT(*) FROM VW_FIR_ACTIVE_EVIDENCE').fetchone()[0] == 0
    assert database.execute('SELECT COUNT(*) FROM VW_FIR_VERIFIED_OUTCOMES').fetchone()[0] == 0


@pytest.mark.parametrize('field', ['project_id', 'sql_asset_id', 'sttm_id', 'publication_version_id',
                                  'context_key', 'upload_request_id', 'processing_generation'])
def test_ledger_scope_is_intersection_not_widening(database, field):
    scope = active_run(database)
    scope[field] = 'other'
    database.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET WORK_SCOPE=?', (json.dumps(scope),))
    assert not database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE').fetchall()


@pytest.mark.parametrize('status', ['running', 'completed', 'failed', 'paused', 'cancelled'])
def test_durable_job_controls_token_liveness(database, status):
    scope = active_run(database)
    database.execute('INSERT INTO TBL_FIR_LEARNING_JOBS VALUES (?,?,?)', ('job', status, json.dumps(scope)))
    database.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET METADATA=?', (json.dumps({'learning_job_id': 'job'}),))
    assert bool(database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE').fetchall()) == (status == 'running')


@pytest.mark.parametrize('kind', ['inference', 'recommendation'])
def test_writes_rollback_if_token_expires_during_handler(database, kind):
    active_run(database)
    session = GuardSession(database, expire_after=3)
    result = invoke(kind, session)
    assert result['status'] == 'rejected'
    assert session.writes == [] and session.receipts == set()
    assert session.commands[-1][0] == 'ROLLBACK'
    assert 'SET STARTED_AT=STARTED_AT' in session.commands[1][0]


@pytest.mark.parametrize('kind', ['inference', 'recommendation'])
def test_live_write_and_retry_remain_idempotent(database, kind):
    active_run(database)
    session = GuardSession(database)
    first = invoke(kind, session)
    assert first['status'] == 'success'
    before = list(session.writes)
    assert invoke(kind, session)['status'] == 'success'
    assert before == session.writes


@pytest.mark.parametrize('kind', ['inference', 'recommendation'])
def test_handlers_reject_model_context_spoof(database, kind):
    active_run(database)
    session = GuardSession(database)
    if kind == 'inference':
        result = embedded('sp-fir-store-inference.sql')['store_inference'](
            session, 'f0', 'rule', 'summary', '{}', .8, 'notes', context_key='spoof', fir_run_id='run')
    else:
        result = embedded('sp-fir-store-recommendation.sql')['store_recommendation'](
            session, 'f0', 'agent', 'trigger', 'rule', 1, '{}', .8, 'notes', context_key='spoof', fir_run_id='run')
    assert result['status'] == 'rejected' and not session.receipts


def test_recommendation_handler_rejects_project_spoof(database):
    active_run(database)
    result = embedded('sp-fir-store-recommendation.sql')['store_recommendation'](
        GuardSession(database), 'f0', 'agent', 'trigger', 'rule', 1, '{}', .8, 'notes',
        applicable_projects='["other"]', fir_run_id='run')
    assert result['status'] == 'rejected'


@pytest.mark.parametrize('scope', [{'project_id': 'other'}, {'sttm_id': 'other'}, {'context_key': 'other'}, {'sql_asset_id': 'other'}])
def test_pending_handler_rejects_scope_mismatch(database, scope):
    active_run(database)
    result = embedded('sp-fir-read-pending-records.sql')['read_pending_records'](GuardSession(database), fir_run_id='run', **scope)
    assert result['status'] == 'rejected'


@pytest.mark.parametrize('generation,expected', [('gen', 1), ('new', 0), ('', 0)])
def test_document_handler_reads_only_admitted_reference_generation(database, generation, expected):
    active_run(database)
    database.execute('CREATE TABLE TBL_FIR_ASSET_TABLE_REFERENCES (SQL_ASSET_ID,PROJECT_ID,ATTRIBUTES,REFERENCE_ID,RAW_IDENTIFIER,REFERENCE_ROLE,RESOLUTION_STATUS,RESOLVED_FQN,CANDIDATE_FQNS,SEMANTIC_TABLE_VIEW_ID,SEMANTIC_STATUS,RESOLUTION_METHOD,RESOLUTION_CONFIDENCE)')
    database.execute('INSERT INTO TBL_FIR_ASSET_TABLE_REFERENCES VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
        ('asset','p',json.dumps({'verification_generation':generation}),'ref','D.S.T','source','resolved','D.S.T','[]','view','active','catalog',1))
    doc = Row({key: None for key in ['ENTITY_TYPE','ENTITY_IDS','TITLE','SQL_KIND','DIALECT','DESCRIPTION',
        'SOURCE_LABEL','AUTHOR_NAME','TAGS','CREATED_AT','UPDATED_AT']})
    doc.update(SQL_ASSET_ID='asset',PROJECT_ID='p',ATTRIBUTES={},STATUS='active',SQL_TEXT='SELECT 1')
    session = Mock()
    commands = []
    def sql(statement, params=None):
        commands.append((statement, params))
        assert statement.count('?') == len(params or [])
        if 'TBL_FIR_ASSET_TABLE_REFERENCES' in statement:
            return query([Row(dict(row)) for row in database.execute(translated(statement), params)])
        if 'TBL_WORKBENCH_CLIENT_SQL_ASSETS' in statement:
            return query([doc])
        if 'VW_FIR_ACTIVE_EVIDENCE' in statement:
            return query([Row(dict(row)) for row in database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE')])
        if 'TBL_WORKBENCH_INFERENCES' in statement:
            assert 'TO_VARCHAR(PROJECT_ID)=?' in statement and params[-1] == 'p'
        return query([])
    session.sql.side_effect = sql
    result = embedded('sp-fir-read-documents.sql')['read_documents'](session, asset_id='asset', fir_run_id='run')
    assert result['status'] == 'success'
    assert len(result['documents'][0]['table_references']) == expected
    assert not any('ORDER BY CREATED_AT DESC LIMIT 1' in sql for sql, _ in commands)


def test_generation_change_invalidates_proof_and_does_not_skip_new_work(database):
    evidence(database)
    outcome(database)
    assert admitted(database) == []
    database.execute('UPDATE TBL_AGENT_FIR_360 SET FEEDBACK_PAYLOAD=?',
                     (json.dumps({'sql_asset_id':'asset','upload_request_id':'new-upload','processing_generation':'new-gen'}),))
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()
    assert admitted(database) == []  # old scope must not see the new generation


def test_prior_context_cache_never_exposes_cross_project_inferences():
    compact = embedded('sp-fir-read-pending-records.sql')['_compact_evidence']
    data = {'prior_inferences': [{'PROJECT_ID':'p','SUBJECT_KEY':'D.S.T'},
                                {'PROJECT_ID':'other','SUBJECT_KEY':'D.S.T'}, {'SUBJECT_KEY':'D.S.T'}]}
    assert compact(data, 'p')['prior_inferences'] == data['prior_inferences'][:1]
    assert compact(data, None)['prior_inferences'] == []


def test_application_carries_scope_and_job_creation_is_generation_specific():
    service = application(receipt(outcome_kind='inference_only'))
    scopes = []
    jobs = []
    service._persisted_job_patterns = Mock(return_value=[])
    service.get_job = Mock(return_value=None)
    for generation in ['gen', 'new-gen', 'gen']:
        job = service.create_learning_job(asset_id='asset', project_id='p', patterns=[],
            upload_request_id='upload', processing_generation=generation)
        jobs.append(job.learning_job_id)
        calls = [call for call in service._session.sql.call_args_list if call.kwargs.get('params')
                 and 'FLATTEN' in call.args[0]]
        documents = json.loads(calls[-1].kwargs['params'][0])
        scope = documents[0]['PAYLOAD']['work_scope']
        assert all(item['PAYLOAD']['work_scope'] == scope for item in documents)
        scopes.append(scope)
    assert jobs[0] == jobs[2] and jobs[0] != jobs[1]
    service._process_work_item('agent_semantic_enrichment',
        {'asset_id':'asset', 'learning_job_id':jobs[0], 'pattern_count':1, 'work_scope':scopes[0]})
    assert service._session.call.call_args.args[1]['precomputation_context'] == scopes[0]


@pytest.mark.parametrize('extra', [{'processing_generation':'gen'}, {'upload_request_id':'upload'},
                                  {'publication_version_id':'1'}, {'sttm_id':'s','publication_version_id':'1',
                                   'upload_request_id':'upload','processing_generation':'gen'}])
def test_job_creation_rejects_inconsistent_scope_before_storage(extra):
    service = application({})
    with pytest.raises(ValueError):
        service.create_learning_job(asset_id='asset', project_id='p', patterns=[], **extra)
    service._session.sql.assert_not_called()


def test_publication_job_has_no_document_asset_wildcard():
    service = application({})
    service._persisted_job_patterns = Mock(return_value=[])
    service.get_job = Mock(return_value=None)
    service.create_learning_job(asset_id='sttm_s', project_id='p', sttm_id='s', publication_version_id='7', patterns=[])
    calls = [call for call in service._session.sql.call_args_list if call.kwargs.get('params') and 'FLATTEN' in call.args[0]]
    scope = json.loads(calls[0].kwargs['params'][0])[0]['PAYLOAD']['work_scope']
    assert scope == {'project_id':'p','sttm_id':'s','publication_version_id':'7'}


def test_sql_terminal_closure_and_expiration_transaction_contract():
    assert NATIVE.index('SET STATUS=IFF(EXPIRES_AT') < NATIVE.index('SELECT COUNT(DISTINCT FIR_RECORD_ID) INTO :v_proven_count')
    exhausted = NATIVE.split('IF (v_active >= v_parallel', 1)[1].split('END IF;', 1)[0]
    assert 'COMMIT;' in exhausted and 'ROLLBACK;' not in exhausted
    assert "SET STATUS='failed', COMPLETED_AT=CURRENT_TIMESTAMP()" in NATIVE
    assert "v_task <> 'stream_triggered'" in NATIVE
    assert 'scope_prerequisite_missing' in NATIVE
    assert ':v_sttm IS NOT NULL OR' not in NATIVE
    no_change = (PROCEDURES / 'sp-fir-record-no-change.sql').read_text()
    assert 'BEGIN TRANSACTION;' in no_change and 'COMMIT;' in no_change and 'EXCEPTION WHEN OTHER THEN' in no_change
    assert no_change.index('SET STARTED_AT=STARTED_AT') < no_change.index('SELECT COUNT(*)')
    assert no_change.count('VW_FIR_ACTIVE_EVIDENCE') == 2


@pytest.mark.parametrize('context,publication,expected', [('ctx', '7', 1), ('other','7',0), ('ctx','8',0)])
def test_actual_admission_intersects_manual_publication_context(database, context, publication, expected):
    evidence(database)
    database.execute('UPDATE TBL_AGENT_FIR_360 SET STTM_ID=?, CONTEXT_KEY=?, FEEDBACK_PAYLOAD=?',
                     ('sttm', 'ctx', json.dumps({'publication_version_id':'7'})))
    section = NATIVE.split('INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE', 1)[1]
    sql = 'SELECT :v_run_id' + section.split('SELECT :v_run_id', 1)[1].split(';', 1)[0]
    sql = sql.replace('SELECT :v_run_id,', 'SELECT :v_run_id AS RUN_ID,')
    rows = database.execute(translated(sql, v_run_id='manual', v_project='p', v_sttm='sttm',
        v_context=context, v_publication=publication, v_asset=None, v_upload=None, v_generation=None, v_batch=10)).fetchall()
    assert len(rows) == expected


@pytest.mark.parametrize('field', ['REQUEST_ID','PROCESSING_ID','PROJECT_ID','RESULT_PAYLOAD'])
def test_upload_request_and_generation_must_match_durable_identity(database, field):
    active_run(database)
    value = json.dumps({'asset_id':'other'}) if field == 'RESULT_PAYLOAD' else 'other'
    database.execute(f'UPDATE TBL_SQL_UPLOAD_REQUESTS SET {field}=?', (value,))
    assert not database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE').fetchall()


def test_queue_passes_exact_work_item_scope():
    from test_fir_outcome_lifecycle import queue_session
    response = receipt(outcome_kind='inference_only')
    session = queue_session(response)
    responses = list(session.sql.side_effect)
    scope = {'project_id':'p', 'sql_asset_id':'asset', 'upload_request_id':'upload', 'processing_generation':'old'}
    responses[0] = query([{'WORK_ITEM_ID':'item','ATTEMPT_COUNT':0,'PAYLOAD':{'work_scope':scope}}])
    session.sql.side_effect = responses
    assert embedded('sp-fir-process-learning-queue.sql')['_run_agent'](session, 'job', 'asset') == 'success'
    assert session.call.call_args.args[1]['precomputation_context'] == scope


def test_document_event_persists_request_generation_and_asset_identity():
    from app.core.fir_document_ingestion import enqueue_fir_document_event
    from app.core.config import Settings
    session = Mock()
    enqueue_fir_document_event(session, 'asset', 'p', [], settings=Settings(),
                               processing_generation='old', upload_request_id='upload')
    payload = json.loads(session.sql.call_args.args[1][-1])
    assert payload['processing_generation'] == 'old'
    assert payload['upload_request_id'] == 'upload'
    assert payload['sql_asset_id'] == 'asset'


def test_enrichment_reads_project_scoped_prior_knowledge_using_actual_handler():
    handler = embedded('sp-fir-enrich-context.sql')
    handler['_consume_trigger_stream'] = lambda session: None
    handler['_semantic_evidence'] = lambda *args: []
    handler['_readable_evidence'] = lambda *args, **kwargs: []
    calls = []
    records = [Row(FIR_RECORD_ID='f', FIR_RECORD_KEY='key', PROJECT_ID='p', STTM_ID=None,
                   CONTEXT_KEY='ctx', SNAPSHOT_ID=None, MILESTONE='event', FEEDBACK_PAYLOAD={},
                   SOURCE_TYPE='implicit', SOURCE_EVENT_TYPE='event', EVIDENCE_CONTEXT_ID=None)]
    session = Mock()
    def execute(sql, params=None):
        calls.append((sql, params))
        assert sql.count('?') == len(params or [])
        if 'SELECT f.FIR_RECORD_ID' in sql:
            return query(records)
        if 'FROM __STTM_METADATA_NAMESPACE__.TBL_WORKBENCH_INFERENCES' in sql:
            assert 'TO_VARCHAR(PROJECT_ID)=?' in sql and params == ['p','p']
        if 'MERGE INTO' in sql:
            payload = next(json.loads(value) for value in params if isinstance(value, str) and value.startswith('{') and 'prior_inferences' in value)
            assert payload['prior_inferences'] == []
        return query([])
    session.sql.side_effect = execute
    result = handler['enrich_context'](session, 1)
    assert not result.get('errors') and not result.get('failures')
    assert any('TBL_WORKBENCH_INFERENCES' in sql for sql, _ in calls)


@pytest.mark.parametrize('kind', ['documents','pending','semantic'])
def test_read_handlers_discard_results_when_token_expires_before_return(database, kind):
    active_run(database)
    session = Mock()
    checks = [0]
    def execute(sql, params=None):
        if 'VW_FIR_ACTIVE_EVIDENCE' in sql:
            checks[0] += 1
            if checks[0] > 1:
                return query([])
            if kind == 'semantic':
                return query([Row(SOURCE_TABLES=['D.S.T'],TARGET_TABLE=None)])
            return query([Row(dict(row)) for row in database.execute('SELECT * FROM VW_FIR_ACTIVE_EVIDENCE')])
        return query([])
    session.sql.side_effect = execute
    assert invoke(kind, session)['status'] == 'rejected'


def test_no_change_sql_accepts_live_exact_prior_provenance(database):
    active_run(database)
    database.execute("UPDATE TBL_WORKBENCH_INFERENCES SET CREATED_AT='2000-01-01'")
    text = (PROCEDURES / 'sp-fir-record-no-change.sql').read_text()
    select = 'SELECT COUNT(*)' + text.split('SELECT COUNT(*)',1)[1].split(';',1)[0]
    assert database.execute(translated(select.replace('INTO :matched',''),
        FIR_RUN_ID='run', FIR_RECORD_ID='f0', INFERENCE_ID='f0_run')).fetchone()[0] == 1


@pytest.mark.parametrize('kind', ['no_change','reused_recommendation'])
def test_old_generation_learning_cannot_be_reused_under_new_admission(database, kind):
    evidence(database)
    object_id = outcome(database, kind=kind, run='old')
    database.execute('UPDATE TBL_AGENT_FIR_360 SET FEEDBACK_PAYLOAD=?',
        (json.dumps({'sql_asset_id':'asset','upload_request_id':'upload','processing_generation':'new'}),))
    database.execute('UPDATE TBL_FIR_CONTEXT_EVIDENCE SET EVIDENCE_PAYLOAD=?',
        (json.dumps({'feedback':{'upload_request_id':'upload','processing_generation':'new'}}),))
    database.execute("INSERT INTO TBL_FIR_RUN_EVIDENCE VALUES ('new','f0','p',NULL,'asset',NULL,'upload','new',NULL)")
    database.execute('INSERT INTO TBL_FIR_AGENT_BUDGET_LEDGER VALUES (?,?,?,?,?,?,?)',
        ('new','success','2000-01-02','2000-01-04','2000-01-05',json.dumps({'project_id':'p'}),'{}'))
    database.execute('INSERT INTO TBL_FIR_RUN_OUTCOMES VALUES (?,?,?,?,?,?)',
        ('new','f0',kind,object_id,json.dumps({'reason':'reuse'}),'2000-01-03'))
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()


def test_integrated_deployment_rendering_and_all_modified_python_compile():
    import io
    from snowflake.connector.util_text import split_statements
    from scripts import bootstrap_sttm_metadata_infra as bootstrap
    assert bootstrap.ROOT_DIR == PROCEDURES.parents[3]
    names = ['sp-fir-run-agent-native.sql','sp-fir-read-documents.sql','sp-fir-read-pending-records.sql',
             'sp-fir-read-semantic-evidence.sql','sp-fir-store-inference.sql','sp-fir-store-recommendation.sql',
             'sp-fir-record-no-change.sql','sp-fir-enrich-context.sql','sp-fir-process-learning-queue.sql']
    counts = []
    for name in names:
        text = bootstrap.render_sql((PROCEDURES / name).read_text(), 'TEST_DB.METADATA', warehouse='TEST_WH')
        assert '__STTM_METADATA_NAMESPACE__' not in text
        statements = list(split_statements(io.StringIO(text)))
        assert statements
        counts.append(len(statements))
        if 'LANGUAGE PYTHON' in text:
            compile(text.split('$$',2)[1], name, 'exec')
    assert counts == [5,2,3,2,3,4,1,1,1]
    schema = (PROCEDURES.parent / 'tables/fir_v2_schema.sql').read_text()
    for table, column in [('TBL_FIR_LEARNING_JOBS','WORK_SCOPE'),('TBL_FIR_AGENT_BUDGET_LEDGER','WORK_SCOPE'),
                          ('TBL_FIR_AGENT_BUDGET_LEDGER','EXPIRES_AT'),('TBL_FIR_RUN_EVIDENCE','UPLOAD_REQUEST_ID'),
                          ('TBL_FIR_RUN_EVIDENCE','PROCESSING_GENERATION'),('TBL_FIR_RUN_EVIDENCE','CONTEXT_KEY')]:
        assert f'{table} ADD COLUMN IF NOT EXISTS {column}' in schema
