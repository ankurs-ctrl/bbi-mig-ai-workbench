"""Offline behavioral coverage of shipped FIR SQL and embedded handlers.

SQLite executes sqlglot-translated relational statements; it is not a substitute
for live Snowflake Scripting compilation or concurrency acceptance testing.
"""
import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import sqlglot
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[5]
PROCEDURES = ROOT / 'infra/snowflake/fir_system/procedures'
NATIVE = (PROCEDURES / 'sp-fir-run-agent-native.sql').read_text(encoding='utf-8')


def embedded(name):
    path = PROCEDURES / name
    namespace = {}
    exec(compile(path.read_text(encoding='utf-8').split('$$', 2)[1], str(path), 'exec'), namespace)
    return namespace


def assert_supported_subqueries(tree):
    """Reject Snowflake's correlated EXISTS/OR shape before SQLite can accept it."""
    from sqlglot.optimizer.scope import build_scope
    for exists in tree.find_all(exp.Exists):
        scope = build_scope(exists.this)
        if not scope or not scope.external_columns:
            continue
        ancestor = exists.parent
        while ancestor is not None and not isinstance(ancestor, (exp.Select, exp.Subquery)):
            assert not isinstance(ancestor, exp.Or), 'Snowflake forbids correlated EXISTS beneath OR'
            ancestor = ancestor.parent


def translated(sql, **bindings):
    tree = sqlglot.parse_one(sql.replace('__STTM_METADATA_NAMESPACE__.', ''), read='snowflake')
    assert_supported_subqueries(tree)
    assert not isinstance(tree, exp.Command)
    def bind(node):
        if isinstance(node, exp.Placeholder) and node.name in bindings:
            return exp.convert(bindings[node.name])
        if isinstance(node, exp.Struct):
            arguments = []
            for item in node.expressions:
                arguments.extend([exp.Literal.string(item.this.name), item.expression])
            return exp.Anonymous(this='JSON_OBJECT', expressions=arguments)
        if isinstance(node, exp.ArrayAgg):
            return exp.Anonymous(this='JSON_GROUP_ARRAY', expressions=[node.this])
        if isinstance(node, exp.Array):
            return exp.Anonymous(this='JSON_ARRAY', expressions=node.expressions)
        if isinstance(node, exp.Cast) and isinstance(node.this, exp.JSONExtract):
            # Snowflake VARIANT::VARCHAR unquotes strings; SQLite -> does not.
            return exp.JSONExtractScalar(this=node.this.this, expression=node.this.expression)
        if isinstance(node, exp.Bracket):
            assert len(node.expressions) == 1 and isinstance(node.expressions[0], exp.Literal)
            return exp.Anonymous(this='JSON_EXTRACT', expressions=[
                node.this, exp.Literal.string('$[' + node.expressions[0].this + ']')])
        return node
    # Repeat the pass for children of rewritten dialect container nodes.
    for _ in range(3):
        tree = tree.transform(bind)
    return tree.sql(dialect='sqlite')


@pytest.fixture
def database():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.create_function('ARRAY_LENGTH', 1, lambda value: len(json.loads(value)) if value else None)
    db.create_function('TO_VARCHAR', 1, lambda value: str(value) if value is not None else None)
    schemas = {
        'TBL_FIR_PRECOMPUTE_CONTEXTS': 'PRECOMPUTE_ID,FIR_RECORD_ID,EVIDENCE_CONTEXT_ID,CONTEXT_KEY,SEMANTIC_HASH,SEMANTIC_SNAPSHOT,STATUS,ATTEMPT_COUNT,CREATED_AT,LAST_RESULT',
        'TBL_FIR_PRECOMPUTE_RUN_EVIDENCE': 'RUN_ID,PRECOMPUTE_ID,FIR_RECORD_ID,EVIDENCE_CONTEXT_ID,CONTEXT_KEY,SEMANTIC_HASH,CREATED_AT',
        'TBL_FIR_RUN_OUTCOMES': 'RUN_ID,FIR_RECORD_ID,OUTCOME_KIND,OUTCOME_ID,DETAIL,CREATED_AT',
        'TBL_FIR_RUN_EVIDENCE': 'RUN_ID,FIR_RECORD_ID,PROJECT_ID,STTM_ID,SQL_ASSET_ID,PUBLICATION_VERSION_ID,UPLOAD_REQUEST_ID,PROCESSING_GENERATION,CONTEXT_KEY',
        'TBL_FIR_AGENT_BUDGET_LEDGER': 'RUN_ID,STATUS,STARTED_AT,COMPLETED_AT,EXPIRES_AT,WORK_SCOPE,METADATA',
        'TBL_SQL_UPLOAD_REQUESTS': 'REQUEST_ID,PROCESSING_ID,PROJECT_ID,RESULT_PAYLOAD,REQUEST_PAYLOAD',
        'TBL_FIR_LEARNING_JOBS': 'LEARNING_JOB_ID,STATUS,WORK_SCOPE',
        'TBL_AGENT_FIR_360': 'FIR_RECORD_ID,PROJECT_ID,STTM_ID,FEEDBACK_PAYLOAD,PROCESSING_STAGE,CREATED_AT,EVIDENCE_CONTEXT_ID,CONTEXT_KEY,FIR_RECORD_KEY',
        'TBL_FIR_CONTEXT_EVIDENCE': 'EVIDENCE_CONTEXT_ID,EVIDENCE_STATUS,PROJECT_ID,EVIDENCE_PAYLOAD,STTM_ID,CONTEXT_KEY',
        'TBL_FIR_AGENT_RECOMMENDATIONS': 'AGENT_RECOMMENDATION_ID,FIR_RECORD_ID,APPLICABLE_PROJECTS,AGENT_PAYLOAD,STATUS,CREATED_AT,BUNDLE_VERSION_ID',
        'TBL_SEMANTIC_BUNDLE_VERSIONS': 'BUNDLE_VERSION_ID,PROJECT_ID,SQL_ASSET_ID,STTM_ID,STATUS',
        'TBL_WORKBENCH_INFERENCES': 'INFERENCE_ID,REQUEST_ID,PROJECT_ID,STATUS,CREATED_AT,PROVENANCE',
    }
    for table, columns in schemas.items():
        db.execute(f'CREATE TABLE {table} ({columns})')
    for table, columns in {
        'TBL_AGENT_FIR_360': ['SOURCE_EVENT_TYPE'],
        'TBL_FIR_CONTEXT_EVIDENCE': ['SEMANTIC_HASH'],
        'TBL_FIR_AGENT_RECOMMENDATIONS': ['CONTEXT_KEY'],
        'TBL_WORKBENCH_INFERENCES': ['CONTEXT_KEY'],
        'TBL_SEMANTIC_BUNDLE_VERSIONS': ['WORKSPACE_CONTEXT_KEY','WORKSPACE_CONTEXT_HASH'],
    }.items():
        for column in columns:
            db.execute(f'ALTER TABLE {table} ADD COLUMN {column}')
    for view in re.findall(r'CREATE OR REPLACE VIEW (.*?);', NATIVE, re.S):
        db.execute(translated('CREATE VIEW ' + view))
    db.execute('INSERT INTO TBL_SQL_UPLOAD_REQUESTS VALUES (?,?,?,?,?)',
               ('upload', 'gen', 'p', json.dumps({'asset_id': 'asset'}), '{}'))
    yield db
    db.close()


def evidence(db, record='f0', stage='pending'):
    db.execute('INSERT INTO TBL_AGENT_FIR_360 (FIR_RECORD_ID,PROJECT_ID,STTM_ID,FEEDBACK_PAYLOAD,PROCESSING_STAGE,CREATED_AT,EVIDENCE_CONTEXT_ID,CONTEXT_KEY,FIR_RECORD_KEY) VALUES (?,?,?,?,?,?,?,?,?)',
               (record, 'p', None, json.dumps({'sql_asset_id': 'asset', 'upload_request_id': 'upload',
                'processing_generation': 'gen'}), stage, record, record, None, record))
    db.execute('INSERT INTO TBL_FIR_CONTEXT_EVIDENCE (EVIDENCE_CONTEXT_ID,EVIDENCE_STATUS,PROJECT_ID,EVIDENCE_PAYLOAD,STTM_ID,CONTEXT_KEY) VALUES (?,?,?,?,?,?)',
               (record, 'ready', 'p', json.dumps({'feedback': {'upload_request_id': 'upload', 'processing_generation': 'gen'}}), None, record))


def outcome(db, record='f0', kind='new_inference', run='run', project='p', status=None, provenance_run=None):
    db.execute('INSERT INTO TBL_FIR_AGENT_BUDGET_LEDGER VALUES (?,?,?,?,?,?,?)',
               (run, 'agent_error', '2000-01-02', '2000-01-04', '2000-01-05', json.dumps({'project_id': 'p'}), '{}'))
    db.execute('INSERT INTO TBL_FIR_RUN_EVIDENCE VALUES (?,?,?,?,?,?,?,?,?)',
               (run, record, 'p', None, 'asset', None, 'upload', 'gen', None))
    object_id = record + '_' + run
    db.execute('INSERT INTO TBL_FIR_RUN_OUTCOMES VALUES (?,?,?,?,?,?)',
               (run, record, kind, object_id, json.dumps({'reason': 'Already supported'}), '2000-01-03'))
    if kind in ('new_inference', 'no_change'):
        db.execute('INSERT INTO TBL_WORKBENCH_INFERENCES (INFERENCE_ID,REQUEST_ID,PROJECT_ID,STATUS,CREATED_AT,PROVENANCE) VALUES (?,?,?,?,?,?)',
                   (object_id, record, project, status or 'active',
                    '2000-01-01' if kind == 'no_change' else '2000-01-02',
                    json.dumps({'fir_record_id': record, 'fir_run_id': provenance_run or run})))
    else:
        db.execute('INSERT INTO TBL_FIR_AGENT_RECOMMENDATIONS (AGENT_RECOMMENDATION_ID,FIR_RECORD_ID,APPLICABLE_PROJECTS,AGENT_PAYLOAD,STATUS,CREATED_AT,BUNDLE_VERSION_ID) VALUES (?,?,?,?,?,?,?)',
                   (object_id, record, json.dumps([project]), json.dumps({'fir_run_id': provenance_run or run}),
                    status or ('draft' if kind == 'curation_draft' else 'active'),
                    '2000-01-01' if kind == 'reused_recommendation' else '2000-01-02',
                    object_id if kind == 'curation_draft' else None))
        if kind == 'curation_draft':
            db.execute('INSERT INTO TBL_SEMANTIC_BUNDLE_VERSIONS (BUNDLE_VERSION_ID,PROJECT_ID,SQL_ASSET_ID,STTM_ID,STATUS) VALUES (?,?,?,?,?)',
                       (object_id, project, 'asset', None, 'draft'))
    return object_id


@pytest.mark.parametrize('kind', ['new_recommendation', 'curation_draft', 'new_inference', 'reused_recommendation', 'no_change'])
def test_actual_verification_view_accepts_each_persisted_terminal_outcome(database, kind):
    evidence(database)
    outcome(database, kind=kind)
    rows = database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()
    assert len(rows) == 1 and rows[0]['OUTCOME_KIND'] == kind
    if kind == 'curation_draft':
        assert rows[0]['RECOMMENDATION_STATUS'] == 'draft'
        assert database.execute('SELECT STATUS FROM TBL_SEMANTIC_BUNDLE_VERSIONS').fetchone()[0] == 'draft'


@pytest.mark.parametrize('kind', ['new_recommendation', 'curation_draft', 'new_inference', 'reused_recommendation', 'no_change'])
def test_actual_verification_view_rejects_wrong_project(database, kind):
    evidence(database)
    outcome(database, kind=kind, project='other')
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()


@pytest.mark.parametrize('kind', ['new_recommendation', 'curation_draft', 'new_inference'])
def test_model_claim_or_wrong_invocation_is_not_server_provenance(database, kind):
    evidence(database)
    outcome(database, kind=kind, provenance_run='invented')
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()


def test_invalid_draft_bundle_and_no_change_without_reason_do_not_resolve(database):
    evidence(database)
    outcome(database, kind='curation_draft')
    database.execute("UPDATE TBL_SEMANTIC_BUNDLE_VERSIONS SET SQL_ASSET_ID='other'")
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()
    evidence(database, 'f1')
    outcome(database, record='f1', run='run1', kind='no_change')
    database.execute("UPDATE TBL_FIR_RUN_OUTCOMES SET DETAIL='{}'")
    assert not database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchall()


def admitted(db, batch=10):
    section = NATIVE.split('INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE', 1)[1]
    sql = 'SELECT :v_run_id' + section.split('SELECT :v_run_id', 1)[1].split(';', 1)[0]
    sql = sql.replace('SELECT :v_run_id,', 'SELECT :v_run_id AS RUN_ID,')
    rows = db.execute(translated(sql, v_run_id='next', v_project='p', v_sttm=None,
                                 v_publication=None, v_asset='asset', v_batch=batch,
                                 v_context=None, v_upload='upload', v_generation='gen')).fetchall()
    return [row['FIR_RECORD_ID'] for row in rows]


@pytest.mark.parametrize('size', [1, 10, 11, 31])
def test_real_admission_query_advances_across_bounded_batches_and_job_retries(database, size):
    for index in range(size):
        evidence(database, f'f{index:03}')
    processed = []
    for batch_number in range(size + 1):
        batch = admitted(database)
        if not batch:
            break
        assert len(batch) <= 10
        assert not set(batch) & set(processed)
        for record in batch:
            # Failed whole-run status does not erase valid committed tools.
            outcome(database, record=record, run=f'run_{record}', kind='new_inference')
        processed.extend(batch)
    assert len(processed) == size
    assert batch_number == (size + 9) // 10
    assert admitted(database) == []


def test_partial_batch_retry_selects_only_unresolved_and_claims_are_exclusive(database):
    for index in range(11):
        evidence(database, f'f{index:03}', stage='completed' if index == 0 else 'pending')
    assert len(admitted(database)) == 10  # stage alone is not proof
    for index in range(6):
        outcome(database, record=f'f{index:03}', run=f'run{index}')
    assert admitted(database) == [f'f{index:03}' for index in range(6, 11)]
    database.execute("INSERT INTO TBL_FIR_AGENT_BUDGET_LEDGER VALUES ('busy','running','2000-01-02',NULL,'2999-01-01','{}','{}')")
    database.execute("INSERT INTO TBL_FIR_RUN_EVIDENCE VALUES ('busy','f006','p',NULL,'asset',NULL,'upload','gen',NULL)")
    assert admitted(database) == [f'f{index:03}' for index in range(7, 11)]


class Row(dict):
    def as_dict(self):
        return self


def query(rows):
    return SimpleNamespace(collect=lambda **kwargs: rows)


def receipt(**changes):
    return dict(status='success', agent_invoked=True, errors=[], persisted_agent_outcomes_verified=True,
                scope_complete=True, total_evidence_count=11, verified_evidence_count=11,
                remaining_evidence_count=0, batch_verified_evidence_count=1,
                active_recommendation_count=0, draft_recommendation_count=0, **changes)


def application(response):
    from app.core.config import Settings
    from app.core.target_mapping_patterns import TargetMappingPatternService
    session = Mock()
    session.sql.return_value = query([Row(PATTERN_COUNT=1, ESCALATION_COUNT=1)])
    session.call.return_value = response
    return TargetMappingPatternService(session, Settings(fir_agent_processing_enabled=True))


@pytest.mark.parametrize('kind', ['persisted_learning', 'curation_draft', 'inference_only', 'verified_reuse', 'verified_no_change'])
def test_both_actual_workers_accept_full_scoped_outcomes(kind):
    response = receipt(outcome_kind=kind)
    service = application(response)
    result = service._process_work_item('agent_semantic_enrichment', {'learning_job_id': 'job', 'pattern_count': 1})
    assert result['agent_result'] == response
    handler = embedded('sp-fir-process-learning-queue.sql')
    session = queue_session(response)
    assert handler['_run_agent'](session, 'job', 'asset') == 'success'
    assert "SET STATUS = 'completed'" in session.sql.call_args.args[0]


def queue_session(response):
    session = Mock()
    session.sql.side_effect = [query([{'WORK_ITEM_ID': 'item', 'ATTEMPT_COUNT': 0}]),
                              query([{'updated': 1}]), query([{'PATTERN_COUNT': 1, 'ESCALATION_COUNT': 1}]),
                              query([{'DISCOVERED_PATTERN_COUNT': 1}]), query([{'CNT': 1}]), query([{'updated': 1}])]
    session.call.return_value = response
    return session


@pytest.mark.parametrize('changes', [
    {'status': 'agent_error', 'errors': ['tool rejected']},
    {'scope_complete': None}, {'scope_complete': True, 'remaining_evidence_count': 1},
    {'scope_complete': False, 'remaining_evidence_count': 1, 'verified_evidence_count': 10, 'batch_verified_evidence_count': 0},
    {'persisted_agent_outcomes_verified': False},
])
def test_both_workers_fail_closed_for_failed_or_incomplete_contract(changes):
    response = {**receipt(outcome_kind='verified_no_change'), **changes}
    with pytest.raises((RuntimeError, TimeoutError)):
        application(response)._process_work_item('agent_semantic_enrichment', {'learning_job_id': 'job', 'pattern_count': 1})
    session = queue_session(response)
    assert embedded('sp-fir-process-learning-queue.sql')['_run_agent'](session, 'job', 'asset') == 'retry'
    assert "SET STATUS = 'completed'" not in session.sql.call_args.args[0]


def test_partial_success_is_durable_continuation_not_completion_or_retry_exhaustion():
    from app.core.target_mapping_patterns import _FIRWorkDeferred
    response = {**receipt(), 'scope_complete': False, 'remaining_evidence_count': 1,
                'verified_evidence_count': 10, 'batch_verified_evidence_count': 10}
    with pytest.raises(_FIRWorkDeferred) as deferred:
        application(response)._process_work_item('agent_semantic_enrichment', {'learning_job_id': 'job', 'pattern_count': 1})
    assert deferred.value.result == response
    session = queue_session(response)
    assert embedded('sp-fir-process-learning-queue.sql')['_run_agent'](session, 'job', 'asset') == 'batch_complete'
    assert 'ATTEMPT_COUNT = 0' in session.sql.call_args.args[0]
    assert json.loads(session.sql.call_args.kwargs['params'][0]) == response


@pytest.mark.parametrize('kind,drafts,expected', [('curation_draft', 1, 'curation_pending'),
                                                ('inference_only', 0, 'ready'), ('verified_no_change', 0, 'ready')])
def test_execution_completion_is_distinct_from_curation_and_search(kind, drafts, expected):
    from app.core.config import Settings
    from app.core.target_mapping_patterns import TargetMappingPatternService
    result = {**receipt(outcome_kind=kind), 'draft_recommendation_count': drafts}
    stages = ['document_parse', 'pattern_conflict_analysis', 'agent_semantic_enrichment',
              'recommendation_generation', 'search_index_promotion']
    session = Mock()
    session.sql.side_effect = [query([Row(LEARNING_JOB_ID='job', STATUS='completed', DISCOVERED_PATTERN_COUNT=0)]),
        query([Row(WORK_ITEM_TYPE=stage, STATUS='completed', RESULT=result if stage == 'agent_semantic_enrichment' else {})
               for stage in stages])]
    job = TargetMappingPatternService(session, Settings()).get_job('job')
    assert job.execution_complete is True
    assert job.readiness == expected
    assert job.search_visibility == 'not_applicable'
    assert job.publication_status == ('curation_pending' if drafts else 'not_applicable')


@pytest.mark.parametrize('status', ['completed', 'failed'])
def test_known_no_change_without_scope_complete_never_makes_whole_job_ready(status):
    from app.core.config import Settings
    from app.core.target_mapping_patterns import TargetMappingPatternService
    result = receipt(outcome_kind='verified_no_change')
    result.pop('scope_complete')
    stages = ['document_parse', 'pattern_conflict_analysis', 'agent_semantic_enrichment',
              'recommendation_generation', 'search_index_promotion']
    session = Mock()
    session.sql.side_effect = [query([Row(LEARNING_JOB_ID='job', STATUS=status, DISCOVERED_PATTERN_COUNT=0)]),
        query([Row(WORK_ITEM_TYPE=stage, STATUS='completed', RESULT=result if stage == 'agent_semantic_enrichment' else {})
               for stage in stages])]
    job = TargetMappingPatternService(session, Settings()).get_job('job')
    assert job.execution_complete is False and job.readiness != 'ready'


def summary(db):
    sql = 'SELECT OBJECT_CONSTRUCT(' + NATIVE.split('SELECT OBJECT_CONSTRUCT(', 1)[1].split(';', 1)[0]
    sql = sql.replace('INTO :summary', '')
    def object_construct(*values):
        return json.dumps(dict(zip(values[::2], values[1::2])))
    db.create_function('OBJECT_CONSTRUCT', -1, object_construct)
    return json.loads(db.execute(translated(sql, project_id='p', sttm_id=None,
                                            asset_id='asset', publication_id=None, context_id=None,
                                            upload_id='upload', generation_id='gen', v_precompute=None, v_semantic_hash=None)).fetchone()[0])


def test_real_scope_summary_counts_whole_backlog_including_unready_records(database):
    for index in range(11):
        evidence(database, f'f{index:03}')
    database.execute("UPDATE TBL_FIR_CONTEXT_EVIDENCE SET EVIDENCE_STATUS='pending' WHERE EVIDENCE_CONTEXT_ID='f010'")
    for record in admitted(database):
        outcome(database, record=record, run='run_' + record)
    counts = summary(database)
    assert counts['total'] == 11 and counts['remaining'] == 1
    assert admitted(database) == []  # absence of admissible work is not completion
    database.execute("UPDATE TBL_FIR_CONTEXT_EVIDENCE SET EVIDENCE_STATUS='ready'")
    assert admitted(database) == ['f010']
    outcome(database, record='f010', run='last', kind='curation_draft')
    counts = summary(database)
    assert counts['total'] == 11 and counts['remaining'] == 0
    assert counts['inferences'] == 10 and counts['drafts'] == 1
    assert counts['recommendations'] == 0


class ToolSession:
    """Snowpark SQL boundary with durable receipts and rollback semantics."""
    def __init__(self, fail_receipt=False, valid_bundle=True):
        self.receipts = set()
        self.writes = []
        self.fail_receipt = fail_receipt
        self.valid_bundle = valid_bundle
        self.transaction = None
        self.commands = []

    def sql(self, sql, params=None):
        sql = ' '.join(sql.split())
        self.commands.append((sql, params))
        assert sql.count('?') == len(params or []), 'SQL bind arity must match the shipped handler'
        def collect():
            if sql == 'BEGIN TRANSACTION':
                self.transaction = (set(self.receipts), list(self.writes))
            elif sql == 'ROLLBACK':
                self.receipts, self.writes = self.transaction
            elif sql == 'COMMIT':
                self.transaction = None
            elif sql.startswith('SELECT RUN_ID') and 'VW_FIR_ACTIVE_EVIDENCE' in sql:
                return [Row(RUN_ID='run')]
            elif sql.startswith('UPDATE') and 'SET STARTED_AT=STARTED_AT' in sql:
                pass
            elif sql.startswith('SELECT') and 'TBL_AGENT_FIR_360' in sql:
                return [Row(FIR_RECORD_ID='f0', CONTEXT_KEY='ctx_test', FIR_RECORD_KEY='key',
                            MILESTONE='mapping_ready', PROJECT_ID='p', SOURCE_TABLES=[],
                            TARGET_TABLE='D.S.T', DERIVED_SOURCE_IDS=[])]
            elif sql.startswith('SELECT') and 'TBL_SEMANTIC_BUNDLE_VERSIONS' in sql:
                return [{'BUNDLE_VERSION_ID': 'bundle'}] if self.valid_bundle else []
            elif sql.startswith('SELECT OUTCOME_ID'):
                return [{'OUTCOME_ID': params[2]}] if params[2] in self.receipts else []
            elif sql.startswith('INSERT INTO') and 'TBL_FIR_RUN_OUTCOMES' in sql:
                if self.fail_receipt:
                    raise RuntimeError('receipt storage unavailable')
                self.receipts.add(params[-1])
            elif sql.startswith('UPDATE') and 'SET UPDATED_AT=UPDATED_AT' in sql:
                pass
            elif sql.startswith(('INSERT INTO', 'UPDATE')):
                self.writes.append((sql, params))
            else:
                raise AssertionError(f'Unexpected SQL: {sql}')
            return []
        return SimpleNamespace(collect=collect)


def invoke_tool(kind, session, run='run'):
    if kind == 'inference':
        return embedded('sp-fir-store-inference.sql')['store_inference'](
            session, 'f0', 'business_rule', 'supported meaning', '{}', .8, 'notes', fir_run_id=run)
    return embedded('sp-fir-store-recommendation.sql')['store_recommendation'](
        session, 'f0', 'AGT_MAPPING', 'mapping_ready', 'business_rule', 1,
        json.dumps({'bundle_version_id': 'bundle'} if kind == 'draft' else {}), .8, 'notes', fir_run_id=run)


@pytest.mark.parametrize('kind', ['inference', 'recommendation', 'draft'])
def test_actual_tool_handlers_deduplicate_repeated_calls_and_record_server_provenance(kind):
    session = ToolSession()
    first = invoke_tool(kind, session)
    writes = list(session.writes)
    second = invoke_tool(kind, session)
    key = 'inference_id' if kind == 'inference' else 'recommendation_id'
    assert first[key] == second[key]
    assert session.writes == writes and len(session.receipts) == 1
    inserts = [(sql, params) for sql, params in writes if sql.startswith('INSERT')]
    assert len(inserts) == 1
    sql, params = inserts[0]
    if kind == 'inference':
        assert "'fir_run_id', ?" in sql and params[-2] == 'run'
    else:
        assert json.loads(params[6])['fir_run_id'] == 'run'
        assert params[21] == ('draft' if kind == 'draft' else 'active')
    assert session.commands[-1][0] == 'COMMIT'


@pytest.mark.parametrize('kind', ['inference', 'recommendation', 'draft'])
def test_actual_tool_handlers_roll_back_objects_when_receipt_write_fails(kind):
    session = ToolSession(fail_receipt=True)
    with pytest.raises(RuntimeError, match='receipt storage unavailable'):
        invoke_tool(kind, session)
    assert session.writes == [] and session.receipts == set()
    assert session.commands[-1][0] == 'ROLLBACK'
    session.fail_receipt = False
    assert invoke_tool(kind, session)['status'] == 'success'
    assert len(session.receipts) == 1


def test_actual_draft_tool_rejects_unpersisted_bundle_without_writes():
    session = ToolSession(valid_bundle=False)
    assert invoke_tool('draft', session)['status'] == 'rejected'
    assert session.writes == [] and session.receipts == set()


def test_existing_package_draft_receipt_is_reused_without_activation(database):
    evidence(database)
    outcome(database, kind='curation_draft')
    database.execute("UPDATE TBL_FIR_RUN_OUTCOMES SET OUTCOME_KIND='new_recommendation'")
    row = database.execute('SELECT * FROM VW_FIR_VERIFIED_OUTCOMES').fetchone()
    assert row['OUTCOME_KIND'] == 'curation_draft'
    assert row['RECOMMENDATION_STATUS'] == 'draft'
    assert admitted(database) == []


def test_application_worker_persists_continuation_and_releases_lease():
    from app.schema.fir_patterns import FIRLearningJobResponse
    response = {**receipt(), 'scope_complete': False, 'remaining_evidence_count': 1,
                'verified_evidence_count': 10, 'batch_verified_evidence_count': 10}
    service = application(response)
    service.get_job = Mock(return_value=FIRLearningJobResponse(learning_job_id='job', status='running', discovered_pattern_count=1))
    service._refresh_job = Mock(return_value=service.get_job.return_value)
    service._work_dependencies_complete = Mock(return_value=True)
    owner = [None]
    def execute(sql, params=None):
        if 'SELECT WORK_ITEM_ID' in sql:
            return query([Row(WORK_ITEM_ID='item', WORK_ITEM_TYPE='agent_semantic_enrichment',
                              PAYLOAD={'pattern_count': 1}, ATTEMPT_COUNT=0)])
        if "SET STATUS = 'running'" in sql:
            owner[0] = re.search(r"LEASE_OWNER = '([^']+)'", sql)[1]
            return query([{'updated': 1}])
        if 'SELECT LEASE_OWNER' in sql:
            return query([Row(LEASE_OWNER=owner[0], STATUS='running')])
        if 'ESCALATION_COUNT' in sql:
            return query([Row(PATTERN_COUNT=1, ESCALATION_COUNT=1)])
        assert "SET STATUS = 'pending'" in sql and 'ATTEMPT_COUNT = 0' in sql
        assert 'LEASE_OWNER = NULL' in sql and '"remaining_evidence_count": 1' in sql
        return query([{'updated': 1}])
    service._session.sql.side_effect = execute
    service.process_learning_job('job')
    service._session.call.assert_called_once()
    service._refresh_job.assert_called_once_with('job')


def test_modified_sql_is_split_and_python_handlers_compile_offline():
    import io
    from snowflake.connector.util_text import split_statements
    from scripts.bootstrap_sttm_metadata_infra import render_sql
    names = ['sp-fir-run-agent-native.sql', 'sp-fir-store-inference.sql',
             'sp-fir-store-recommendation.sql', 'sp-fir-process-learning-queue.sql']
    counts = []
    for name in names:
        rendered = render_sql((PROCEDURES / name).read_text(encoding='utf-8'), 'TEST_DB.METADATA', warehouse='TEST_WH')
        assert '__STTM_METADATA_NAMESPACE__' not in rendered
        statements = list(split_statements(io.StringIO(rendered)))
        counts.append(len(statements))
        assert any('CREATE OR REPLACE PROCEDURE' in statement for statement, _ in statements)
        if name != 'sp-fir-run-agent-native.sql':
            compile(rendered.split('$$', 2)[1], name, 'exec')
    assert counts == [5, 3, 4, 1]


def test_reused_full_scope_can_complete_without_another_agent_call():
    response = {**receipt(outcome_kind='verified_reuse'), 'agent_invoked': False}
    assert application(response)._process_work_item(
        'agent_semantic_enrichment', {'learning_job_id': 'job', 'pattern_count': 1})['agent_result'] == response
    session = queue_session(response)
    assert embedded('sp-fir-process-learning-queue.sql')['_run_agent'](session, 'job', 'asset') == 'success'
