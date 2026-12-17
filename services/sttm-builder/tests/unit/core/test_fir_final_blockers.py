"""Focused final-blocker regressions against actual handlers and SQL ASTs."""
import json
import re
from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot import exp

from test_fir_outcome_lifecycle import (
    NATIVE, PROCEDURES, Row, application, assert_supported_subqueries, database,
    embedded, evidence, outcome, query, translated,
)


@pytest.mark.parametrize('sql,bad', [
    ('SELECT * FROM outer_table a WHERE a.x=1 OR EXISTS (SELECT 1 FROM inner_table b WHERE b.x=a.x)', True),
    ('SELECT * FROM outer_table a WHERE a.x=1 OR (a.y=2 AND NOT EXISTS (SELECT 1 FROM inner_table b WHERE b.x=a.x))', True),
    ('SELECT * FROM outer_table a WHERE (a.x=1 OR a.y=2) AND EXISTS (SELECT 1 FROM inner_table b WHERE b.x=a.x)', False),
    ('SELECT * FROM outer_table a WHERE a.x=1 OR EXISTS (SELECT 1 FROM inner_table b WHERE b.x=1)', False),
])
def test_structural_guard_distinguishes_correlation_and_boolean_ancestry(sql, bad):
    if bad:
        with pytest.raises(AssertionError, match='correlated EXISTS'):
            translated(sql)
    else:
        translated(sql)


def test_native_views_and_all_exists_statements_are_dialect_checked():
    for view in re.findall(r'CREATE OR REPLACE VIEW (.*?);', NATIVE, re.S):
        assert_supported_subqueries(sqlglot.parse_one('CREATE VIEW ' + view, read='snowflake'))
    # Token boundaries keep semicolons in strings and nested predicates intact.
    body = NATIVE.split('$$')[1]
    tokens = sqlglot.Tokenizer(dialect='snowflake').tokenize(body)
    checked = 0
    for index, token in enumerate(tokens):
        if token.text.upper() != 'EXISTS':
            continue
        start = index
        while start and tokens[start].text.upper() not in {'SELECT', 'INSERT', 'UPDATE', ';'}:
            start -= 1
        # Choose the outer statement's SELECT rather than EXISTS' inner SELECT.
        while start and tokens[start-1].text != ';' and tokens[start-1].text.upper() not in {'BEGIN', 'THEN'}:
            start -= 1
        candidates = [i for i in range(start, index) if tokens[i].text.upper() in {'SELECT','INSERT','UPDATE'}]
        end = next(i for i in range(index, len(tokens)) if tokens[i].text == ';')
        for candidate in candidates:
            fragment = body[tokens[candidate].start:tokens[end].start]
            try:
                tree = sqlglot.parse_one(fragment, read='snowflake')
            except sqlglot.errors.ParseError:
                continue
            assert_supported_subqueries(tree)
            checked += 1
            break
        else:
            pytest.fail('Unparsed native EXISTS statement')
    assert checked >= 8


def test_embedded_enrichment_and_dispatch_queries_have_no_forbidden_exists_or():
    captured = []
    class Session:
        def sql(self, sql, params=None):
            if sql.lstrip().startswith('SELECT'):
                captured.append(sql)
            if 'AS TOTAL' in sql:
                return query([Row(TOTAL=0,REMAINING=0)])
            return query([])
    embedded('sp-fir-enrich-context.sql')['enrich_context'](Session())
    embedded('sp-fir-precompute-permutations.sql')['_dispatch'](Session(),10)
    assert len(captured) >= 4
    for sql in captured:
        assert_supported_subqueries(sqlglot.parse_one(sql,read='snowflake'))


class DocumentSession:
    """Recording Snowpark boundary; actual resolver/receipt/event handlers run."""
    def __init__(self):
        self.requests, self.references, self.events, self.calls = [], [], {}, []
        self.fail_event = False

    def sql(self, sql, params=None):
        compact = ' '.join(sql.split())
        params = params or []
        self.calls.append((compact, params))
        assert sql.count('?') == len(params)
        if "REQUEST_ID='__admission_lock__'" in sql:
            return query([Row(updated=1)])
        if compact.startswith('SELECT REQUEST_ID,PROCESSING_ID'):
            return query([Row(REQUEST_ID=row[0],PROCESSING_ID=row[4]) for row in self.requests
                          if [row[1],row[2],row[3]] == params])
        if compact.startswith('INSERT INTO TBL_SQL_UPLOAD_REQUESTS'):
            self.requests.append(params)
        elif compact.startswith('MERGE INTO TBL_FIR_ASSET_TABLE_REFERENCES'):
            self.references.extend(json.loads(params[0]))
        elif compact.startswith('SELECT ATTRIBUTES'):
            return query([Row(ATTRIBUTES=item) for item in self.references
                if [item['asset_id'],item['project_id'],item['verification_generation']] == params])
        elif compact.startswith('MERGE INTO TBL_WORKBENCH_FIR_EVENTS'):
            if self.fail_event:
                raise RuntimeError('event write failed')
            self.events[params[0]] = json.loads(params[-1])
        return query([])


def prepare_resolver(monkeypatch):
    from app.core.fir_asset_resolver import FIRAssetTableResolver
    monkeypatch.setattr(FIRAssetTableResolver,'_project_defaults',lambda *_: ('D','S'))
    monkeypatch.setattr(FIRAssetTableResolver,'_catalog',lambda *_: [])
    monkeypatch.setattr(FIRAssetTableResolver,'_resolve',lambda self,**kw: dict(
        raw_identifier=kw['raw_identifier'],reference_role=kw['role'],
        resolution_status='resolved',resolved_fqn=kw['raw_identifier']))


@pytest.mark.parametrize('event_type',['document.excel_upload','document.csv_upload','document.sql_upload'])
def test_synchronous_document_retry_keeps_one_receipt_generation_and_event(monkeypatch,event_type):
    from app.core.fir_document_ingestion import enqueue_resolved_document
    prepare_resolver(monkeypatch)
    session=DocumentSession()
    settings=SimpleNamespace(qualify_metadata_object_name=lambda name:name)
    kwargs=dict(asset_id='asset',project_id='p',references=[('D.S.T','source')],
                event_type=event_type,priority=False,settings=settings)
    first=enqueue_resolved_document(session,**kwargs)
    second=enqueue_resolved_document(session,**kwargs)
    assert first['upload_request_id']==second['upload_request_id']
    assert first['processing_generation']==second['processing_generation']
    assert len(session.requests)==len(session.events)==len(session.references)==1
    payload=next(iter(session.events.values()))
    assert payload['upload_request_id']==first['upload_request_id']
    assert payload['processing_generation']==session.references[0]['verification_generation']
    assert not any(sql.startswith('DELETE') for sql,_ in session.calls)
    third=enqueue_resolved_document(session,**{**kwargs,'references':[('D.S.OTHER','source')]})
    assert third['processing_generation']!=first['processing_generation']
    assert len(session.requests)==len(session.events)==2
    assert not any('TBL_FIR_LEARNING_JOBS' in sql for sql,_ in session.calls)


@pytest.mark.parametrize('suffix',['.sql','.csv','.xlsx'])
def test_bulk_loader_persists_receipt_and_references_atomically(monkeypatch,suffix):
    from pathlib import Path
    from scripts import load_client_fir_knowledge as loader
    prepare_resolver(monkeypatch)
    session=DocumentSession()
    settings=SimpleNamespace(qualify_metadata_object_name=lambda name:name)
    asset=dict(path=Path('mapping'+suffix),suffix=suffix,content=b'content',sql_text='SELECT 1',
        parsed=SimpleNamespace(to_dict=lambda:{}),source_candidates=['D.S.T'],target_candidates=[],
        event_type='document.sql_upload' if suffix=='.sql' else 'document.excel_upload',mode='learn_from_it')
    refs=loader._persist_asset(session=session,settings=settings,project_id='p',asset=asset)
    assert refs[0]['verification_generation']==asset['processing_generation']
    assert session.calls[0][0]=='BEGIN TRANSACTION' and session.calls[-1][0]=='COMMIT'
    assert len(session.requests)==len(session.events)==1
    session.fail_event=True
    with pytest.raises(RuntimeError,match='event write failed'):
        loader._persist_asset(session=session,settings=settings,project_id='p',asset=asset)
    assert session.calls[-1][0]=='ROLLBACK'


@pytest.mark.parametrize('extension',['csv','xlsx'])
def test_excel_handler_uses_one_durable_identity_for_event_references_and_job(monkeypatch,extension):
    import asyncio
    from io import BytesIO
    from unittest.mock import Mock
    from fastapi import BackgroundTasks,UploadFile
    from app.routers import upload
    prepare_resolver(monkeypatch)
    session=DocumentSession()
    settings=SimpleNamespace(qualify_metadata_object_name=lambda name:name,
                             fir_target_mapping_patterns_v2=True,fir_process_uploads_immediately=False)
    parsed=SimpleNamespace(source_datasets=['D.S.T'],target_tables=[],to_dict=lambda:{})
    monkeypatch.setattr(upload,'parse_excel_mapping',lambda *_:parsed)
    service=Mock()
    service.upsert_patterns.return_value=1
    service.create_learning_job.return_value=SimpleNamespace(learning_job_id='job',status='running')
    monkeypatch.setattr(upload,'TargetMappingPatternService',lambda *_:service)
    async def run():
        return await upload.upload_excel(background_tasks=BackgroundTasks(),client=SimpleNamespace(session=session),
            agent_client=Mock(),settings=settings,project_service=Mock(),
            file=UploadFile(filename='mapping.'+extension,file=BytesIO(b'content')),project_id='p',mode='learn_from_it',
            source_table_hints='',target_table_hint='',sttm_id='',expected_target_table='',logical_target_key='',source_system_key='')
    response=asyncio.run(run())
    assert session.calls[0][0]=='BEGIN TRANSACTION' and session.calls[-1][0]=='COMMIT'
    assert len(session.events)==len(session.requests)==1
    kwargs=service.create_learning_job.call_args.kwargs
    assert kwargs['upload_request_id']==response['upload_request_id']
    assert kwargs['processing_generation']==response['processing_generation']
    assert next(iter(session.events.values()))['processing_generation']==kwargs['processing_generation']
    assert session.references[0]['verification_generation']==kwargs['processing_generation']
    session.fail_event=True
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        asyncio.run(run())
    assert session.calls[-1][0]=='ROLLBACK'


def test_asset_stream_does_not_duplicate_durable_document_events():
    class Session:
        def sql(self,sql,params=None):
            assert 'SELECT REQUEST_ID' in sql
            return query([Row(REQUEST_ID='request')])
    result={'errors':[]}
    count=embedded('sp-fir-collect-feedback.sql')['_collect_document_upload_feedback'](
        Session(),result,[Row(PROJECT_ID='p',SQL_ASSET_ID='asset')])
    assert count==0 and result['errors']==[]


class SemanticSession:
    def __init__(self, db, project='p'):
        self.db, self.project, self.queries = db, project, []

    def sql(self, sql, params=None):
        self.queries.append((sql, params))
        if 'SELECT e.SOURCE_TABLES' in sql:
            return query([Row(SOURCE_TABLES=['D.S.T'], TARGET_TABLE=None, PROJECT_ID=self.project)])
        if 'VW_FIR_ACTIVE_EVIDENCE' in sql:
            return query([Row(RUN_ID='run')])
        if 'TBL_SEMANTIC_VIEW_VERSIONS' in sql:
            tree = sqlglot.parse_one(sql.replace('__STTM_METADATA_NAMESPACE__.', ''), read='snowflake')
            assert_supported_subqueries(tree)
            # Adapt Snowflake FLATTEN to SQLite json_each; retain the actual WHERE,
            # project bind, validation, ordering and limit expressions.
            sql = re.sub(r'LATERAL FLATTEN\(INPUT => curated.PROJECT_IDS\) member',
                         'json_each(curated.PROJECT_IDS) member', sql)
            sql = sql.replace('IS_ARRAY(PROJECT_IDS)', "json_type(PROJECT_IDS)='array'")
            return query([Row(dict(row)) for row in self.db.execute(translated(sql), params)])
        return query([Row(VIEW_ID='v1')])


@pytest.mark.parametrize('projects,status,expected', [
    ('["p"]','validated','mine'), ('["other"]','validated',None),
    ('[]','validated',None), ('null','validated',None),
    ('["p"]','pending',None), ('["p"]','rejected',None),
    ('["other","p"]','validated','mine'),
])
def test_curated_semantics_require_validated_project_membership(database, projects, status, expected):
    database.execute('CREATE TABLE TBL_SEMANTIC_VIEW_VERSIONS (VERSION_ID,VERSION_NUMBER,VERSION_LABEL,BUSINESS_GLOSSARY,RELATIONSHIP_RULES,TRANSFORMATION_PATTERNS,COLUMN_SEMANTICS,DERIVED_SOURCE_PATTERNS,QA_PAIRS,CONFIDENCE,VALIDATION_STATUS,LEARNING_SOURCES,UPDATED_AT,SEMANTIC_VIEW_FQN,PROJECT_IDS,STATUS)')
    database.execute('INSERT INTO TBL_SEMANTIC_VIEW_VERSIONS (VERSION_ID,VERSION_NUMBER,SEMANTIC_VIEW_FQN,PROJECT_IDS,STATUS,VALIDATION_STATUS) VALUES (?,?,?,?,?,?)',
                     ('mine',1,'D.S.T',projects,'active',status))
    database.execute('INSERT INTO TBL_SEMANTIC_VIEW_VERSIONS (VERSION_ID,VERSION_NUMBER,SEMANTIC_VIEW_FQN,PROJECT_IDS,STATUS,VALIDATION_STATUS) VALUES (?,?,?,?,?,?)',
                     ('foreign',99,'D.S.T','["other"]','active','validated'))
    session = SemanticSession(database)
    result = embedded('sp-fir-read-semantic-evidence.sql')['read_semantic_evidence'](session,'D.S.T',fir_run_id='run')
    assert (result['curated_semantic_version'] or {}).get('VERSION_ID') == expected
    enrich = embedded('sp-fir-enrich-context.sql')['_semantic_evidence']
    cache = {}
    first = enrich(session,['D.S.T'],cache,'p')[0]
    second = enrich(session,['D.S.T'],cache,'other')[0]
    assert (first['curated_semantic'] or {}).get('VERSION_ID') == expected
    assert second['curated_semantic']['VERSION_ID'] == 'foreign'
    assert len(cache) == 2


@pytest.mark.parametrize('columns,count,accepted', [
    ([('A','v1'),('B','v1')],2,True),
    ([('A','v2'),('B','v2')],2,False),
    ([('A','v1'),('B','v2')],2,False),
    ([('A','v1')],2,False),
    ([('A','v1'),('A','v1')],2,False),
    ([],0,False),
])
def test_discovery_pins_version_and_rejects_partial_inventory(columns,count,accepted):
    module = embedded('sp-fir-precompute-permutations.sql')
    class Session:
        def sql(self, sql, params=None):
            if '__SEMANTIC_TABLE_VIEWS_OBJECT__' in sql:
                return query([Row(VIEW_ID='v1',FQN='D.S.T',GENERATED_AT='now',COLUMN_COUNT=count,
                    SEMANTIC_VIEW={'semantic_model':{'attributes':[{'name':'A'},{'name':'B'}]}})])
            assert 'TABLE_VIEW_ID=?' in sql and params == ['D','S','T','v1']
            return query([Row(COLUMN_NAME=name,TABLE_VIEW_ID=version) for name,version in columns if version==params[-1]])
    if accepted:
        result = module['_get_all_semantic_views_with_relationships'](Session(),'META')
        assert result['D.S.T']['view_id']=='v1'
    else:
        with pytest.raises(ValueError, match='inventory'):
            module['_get_all_semantic_views_with_relationships'](Session(),'META')


def test_duplicate_authority_rows_do_not_multiply_active_evidence(database):
    from test_fir_scope_freshness import active_run
    scope=active_run(database)
    database.execute('INSERT INTO TBL_SQL_UPLOAD_REQUESTS SELECT * FROM TBL_SQL_UPLOAD_REQUESTS')
    for _ in range(2):
        database.execute('INSERT INTO TBL_FIR_LEARNING_JOBS VALUES (?,?,?)',('job','running',json.dumps(scope)))
    database.execute('UPDATE TBL_FIR_AGENT_BUDGET_LEDGER SET METADATA=?',(json.dumps({'learning_job_id':'job'}),))
    assert database.execute('SELECT COUNT(*) FROM VW_FIR_ACTIVE_EVIDENCE').fetchone()[0]==1


def test_partial_discovery_rolls_back_offsets_and_never_dispatches(monkeypatch):
    module=embedded('sp-fir-precompute-permutations.sql')
    statements=[]
    class Session:
        def sql(self,sql,params=None):
            statements.append(sql)
            if sql.startswith('SELECT VIEW_ID'):
                return query([Row(VIEW_ID='v2',FQN='D.S.T',GENERATED_AT='now',COLUMN_COUNT=2,SEMANTIC_VIEW={})])
            return query([])
        def call(self,*args):
            pytest.fail('Partial discovery must not dispatch')
    with pytest.raises(ValueError,match='inventory'):
        module['precompute_permutations'](Session())
    assert statements[0]=='BEGIN TRANSACTION' and statements[-1]=='ROLLBACK'
    assert not any('INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_EVIDENCE_ITEMS' in sql for sql in statements)


@pytest.mark.parametrize('publication', [False,True])
@pytest.mark.parametrize('mutation', [None,'project','sttm','publication','asset','request','generation','receipt','job'])
def test_output_verification_uses_exact_current_job_scope(database, publication, mutation):
    evidence(database)
    identifier = outcome(database,kind='new_recommendation')
    scope = dict(project_id='p',sql_asset_id='asset',upload_request_id='upload',processing_generation='gen')
    label = 'asset'
    if publication:
        scope = dict(project_id='p',sttm_id='mapping',publication_version_id='v1')
        label = 'synthetic-publication'
        feedback = json.dumps(dict(publication_version_id='v1',sttm_id='mapping'))
        database.execute('UPDATE TBL_AGENT_FIR_360 SET STTM_ID=?,FEEDBACK_PAYLOAD=?',('mapping',feedback))
        database.execute('UPDATE TBL_FIR_CONTEXT_EVIDENCE SET STTM_ID=?,EVIDENCE_PAYLOAD=?',('mapping',json.dumps({'feedback':json.loads(feedback)})))
        database.execute("UPDATE TBL_FIR_RUN_EVIDENCE SET STTM_ID='mapping',PUBLICATION_VERSION_ID='v1',SQL_ASSET_ID=NULL,UPLOAD_REQUEST_ID=NULL,PROCESSING_GENERATION=NULL")
    database.execute('ALTER TABLE TBL_FIR_AGENT_RECOMMENDATIONS ADD COLUMN PROJECT_ID')
    database.execute('ALTER TABLE TBL_FIR_LEARNING_JOBS ADD COLUMN PROJECT_ID')
    database.execute('ALTER TABLE TBL_FIR_LEARNING_JOBS ADD COLUMN ASSET_ID')
    keys = dict(project='project_id',sttm='sttm_id',publication='publication_version_id',asset='sql_asset_id',request='upload_request_id',generation='processing_generation')
    if mutation in keys:
        scope[keys[mutation]]='wrong'
    database.execute('INSERT INTO TBL_FIR_LEARNING_JOBS VALUES (?,?,?,?,?)',('job','completed',json.dumps(scope),'p',label))
    database.execute('CREATE TABLE TBL_FIR_LEARNING_WORK_ITEMS (LEARNING_JOB_ID,WORK_ITEM_TYPE,STATUS,RESULT)')
    database.execute('INSERT INTO TBL_FIR_LEARNING_WORK_ITEMS VALUES (?,?,?,?)',
        ('other' if mutation=='job' else 'job','agent_semantic_enrichment','completed',json.dumps({'agent_result':{'verification_run_ids':['wrong' if mutation=='receipt' else 'run']}})))
    database.execute('CREATE TABLE VW_FIR_KNOWLEDGE_SEARCH (KNOWLEDGE_ID,KNOWLEDGE_TYPE,SEARCH_TEXT)')
    database.execute('INSERT INTO VW_FIR_KNOWLEDGE_SEARCH VALUES (?,?,?)',(identifier,'recommendation','meaning'))
    service = application({})
    service._settings = SimpleNamespace(qualify_metadata_object_name=lambda name:name)
    service._jobs_table='TBL_FIR_LEARNING_JOBS'
    service._items_table='TBL_FIR_LEARNING_WORK_ITEMS'
    class Session:
        def sql(self, sql, params=None):
            if 'SEARCH_PREVIEW' in sql:
                return SimpleNamespace(collect=lambda **_: [{'RESULT':{'results':[{'KNOWLEDGE_ID':identifier}]}}])
            assert 'invocation.ASSET_ID' not in sql
            sql = re.sub(r'LATERAL FLATTEN\(INPUT => COALESCE\(work.RESULT:agent_result:verification_run_ids,\s*work.RESULT:verification_run_ids\)\) prior',
                "json_each(COALESCE(work.RESULT:agent_result:verification_run_ids,work.RESULT:verification_run_ids)) prior",sql)
            try:
                rows = [dict(row) for row in database.execute(translated(sql),params)]
            except Exception as error:
                pytest.fail(str(error))
            if mutation is None and not rows:
                pytest.fail(translated(sql))
            return SimpleNamespace(collect=lambda **_: rows)
    service._session=Session()
    assert service._learning_output_status(label,'p',[],run_id=None,job_id='job') == ((1,'verified') if mutation is None else (None,'unverified'))
