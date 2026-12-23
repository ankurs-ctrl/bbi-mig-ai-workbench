"""Durable acceptance, caller isolation and stale-generation publication."""
import copy
import json
from pathlib import Path
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import pytest
from app.core.sql_upload_jobs import SqlUploadJobs, fingerprint
from app.core.config import Settings

class Database:
    def __init__(self):
        self.rows=[]
        self.lock=threading.RLock()

class Session:
    def __init__(self, db, caller='alice', role='WORKBENCH'):
        self.db=db; self.caller=caller; self.role=role; self.statements=[]
    def sql(self, query, params=None):
        params=params or []
        self.statements.append(query)
        def collect(**kwargs):
            if query=='BEGIN TRANSACTION': self.db.lock.acquire(); return []
            if query in {'COMMIT','ROLLBACK'}: self.db.lock.release(); return []
            if "REQUEST_ID='__admission_lock__'" in query: return [{'updated':1}]
            mine=[row for row in self.db.rows if row['REQUESTED_BY']==self.caller and row['REQUESTED_ROLE']==self.role]
            if query.startswith('SELECT *'):
                return [copy.deepcopy(row) for row in mine if row['REQUEST_ID']==params[0] and row['PROJECT_ID']==params[1]]
            if query.startswith('SELECT REQUEST_ID'):
                return [{'REQUEST_ID':row['REQUEST_ID']} for row in reversed(mine)
                    if row['PROJECT_ID']==params[0] and row['CONTENT_IDENTITY']==params[1]
                    and row['STATUS'] in {'queued','running','preview_ready','completed'}
                    and not row['REQUEST_PAYLOAD'].get('reuse_request_id')][:1]
            if query.startswith('MERGE'):
                request,project,identity,version,processing_id,payload=params
                self.db.rows.append(dict(REQUEST_ID=request,PROJECT_ID=project,CONTENT_IDENTITY=identity,
                    PROCESSOR_VERSION=version,PROCESSING_ID=processing_id,REQUESTED_BY=self.caller,REQUESTED_ROLE=self.role,
                    REQUEST_PAYLOAD=json.loads(payload),STATUS='queued',GENERATION=0))
                return [{'inserted':1}]
            if query.startswith('UPDATE') and 'SET UPDATED_AT=CURRENT_TIMESTAMP()' in query and 'PROCESSING_ID=?' in query:
                request,project,processing,generation,token=params
                matches=[row for row in mine if row['REQUEST_ID']==request and row['PROJECT_ID']==project
                    and row['PROCESSING_ID']==processing and row['GENERATION']==generation and row['LEASE_TOKEN']==token
                    and not row.get('expired') and row['STATUS'] in {'running','preview_ready'}]
                return [{'updated':len(matches)}]
            if query.startswith('DELETE FROM'): return [{'deleted':0}]
            if "SET STATUS='running'" in query:
                token,request,project=params
                matches=[row for row in mine if row['REQUEST_ID']==request and row['PROJECT_ID']==project
                    and (row['STATUS']=='queued' or row.get('expired'))]
                for row in matches: row.update(STATUS='running',LEASE_TOKEN=token,GENERATION=row['GENERATION']+1,expired=False)
                return [{'updated':len(matches)}]
            if 'SET STATUS=?, STAGE=?' in query:
                status,stage,result,error,request,project,generation,token=params
                matches=[row for row in mine if row['REQUEST_ID']==request and row['PROJECT_ID']==project
                    and row['GENERATION']==generation and row['LEASE_TOKEN']==token
                    and not row.get('expired') and row['STATUS'] in {'running','preview_ready'}]
                for row in matches:
                    row.update(STATUS=status,STAGE=stage,ERROR_CODE=error)
                    if result is not None: row['RESULT_PAYLOAD']=json.loads(result)
                return [{'updated':len(matches)}]
            raise AssertionError(query)
        return SimpleNamespace(collect=collect)

def service(db=None, caller='alice', role='WORKBENCH'):
    return SqlUploadJobs(Session(db or Database(),caller,role), Settings())

def accept(jobs, request='request-123456789', project='501', options=None):
    return jobs.accept(request_id=request,project_id=project,
        identity=fingerprint(b'SELECT 1',project, options or {}),payload={'sql_text':'SELECT 1'})

def test_fingerprint_binds_content_project_processor_and_options(monkeypatch):
    import app.core.sql_upload_jobs as module
    base=fingerprint(b'SELECT 1','501',{})
    assert base==fingerprint(b'SELECT 1','501',{})
    assert base!=fingerprint(b'SELECT 2','501',{})
    assert base!=fingerprint(b'SELECT 1','502',{})
    assert base!=fingerprint(b'SELECT 1','501',{'target':'D.S.T'})
    monkeypatch.setattr(module,'PROCESSOR_VERSION','new-processor')
    assert base!=fingerprint(b'SELECT 1','501',{})

def test_concurrent_identical_uploads_admit_one_logical_processor():
    db=Database()
    def submit(i): return accept(service(db),f'request-{i:016d}')
    with ThreadPoolExecutor(max_workers=6) as pool: rows=list(pool.map(submit,range(6)))
    roots=[row for row in rows if not row['REQUEST_PAYLOAD'].get('reuse_request_id')]
    assert len(roots)==1
    assert all(row['REQUEST_PAYLOAD'].get('reuse_request_id',row['REQUEST_ID'])==roots[0]['REQUEST_ID'] for row in rows)
    assert service(db).claim(roots[0]['REQUEST_ID'],'501')
    assert service(db).claim(roots[0]['REQUEST_ID'],'501') is None

def test_disconnect_and_restart_retrieve_saved_preview_without_new_post():
    db=Database(); first=service(db); row=accept(first)
    claimed=first.claim(row['REQUEST_ID'],'501')
    first.save(claimed,status='preview_ready',result={'asset_id':'asset','parsed_summary':{'ctes':[1]}})
    restarted=service(db)
    restored=restarted.get(row['REQUEST_ID'],'501')
    assert restored['RESULT_PAYLOAD']['parsed_summary']['ctes']==[1]
    assert len(db.rows)==1
    assert restarted.claim(row['REQUEST_ID'],'501') is None  # do not replay a live worker

def test_wrong_project_caller_and_role_cannot_retrieve_upload():
    db=Database(); jobs=service(db); row=accept(jobs)
    assert jobs.get(row['REQUEST_ID'],'502') is None
    assert service(db,'bob').get(row['REQUEST_ID'],'501') is None
    assert service(db,role='OTHER').get(row['REQUEST_ID'],'501') is None
    assert service(db,'bob').claim(row['REQUEST_ID'],'501') is None

def test_failed_generation_is_preserved_and_explicit_reupload_gets_fresh_run():
    jobs=service(); old=accept(jobs); claimed=jobs.claim(old['REQUEST_ID'],'501')
    jobs.save(claimed,status='failed',error='learning_failed',result={'asset_id':'saved'})
    new=accept(jobs,'request-fresh123456')
    assert 'reuse_request_id' not in new['REQUEST_PAYLOAD']
    assert jobs.get(old['REQUEST_ID'],'501')['ERROR_CODE']=='learning_failed'
    assert jobs.get(old['REQUEST_ID'],'501')['RESULT_PAYLOAD']=={'asset_id':'saved'}
    assert jobs.claim(old['REQUEST_ID'],'501') is None

def test_compatible_completed_work_reuses_result_and_changed_context_does_not():
    jobs=service(); row=accept(jobs); claimed=jobs.claim(row['REQUEST_ID'],'501')
    jobs.save(claimed,status='completed',result={'asset_id':'saved'})
    alias=accept(jobs,'request-complete123')
    assert alias['REQUEST_PAYLOAD']['reuse_request_id']==row['REQUEST_ID']
    changed=accept(jobs,'request-changed1234',options={'target':'D.S.OTHER'})
    assert 'reuse_request_id' not in changed['REQUEST_PAYLOAD']

def test_stale_worker_cannot_publish_after_recovery_generation_claim():
    jobs=service(); row=accept(jobs); old=jobs.claim(row['REQUEST_ID'],'501')
    jobs.session.db.rows[0]['expired']=True
    new=jobs.claim(row['REQUEST_ID'],'501')
    assert new['GENERATION']==old['GENERATION']+1
    with pytest.raises(RuntimeError,match='stale delivery rejected'):
        jobs.save(old,status='completed',result={'wrong':'late'})
    jobs.save(new,status='completed',result={'correct':'current'})
    assert jobs.get(row['REQUEST_ID'],'501')['RESULT_PAYLOAD']=={'correct':'current'}

def test_identity_reuse_with_different_options_is_rejected():
    jobs=service(); accept(jobs)
    with pytest.raises(ValueError,match='different content or options'): accept(jobs,options={'target':'other'})


def test_durable_route_accepts_before_parse_learning_or_metadata_work(monkeypatch):
    import asyncio
    from io import BytesIO
    from unittest.mock import Mock
    from fastapi import BackgroundTasks, UploadFile
    from app.routers import upload
    db=Database(); session=Session(db)
    forbidden=Mock(side_effect=AssertionError('Foreground must only durably accept'))
    monkeypatch.setattr(upload,'_prepare_sql_upload',forbidden)
    tasks=BackgroundTasks()
    response=asyncio.run(upload.upload_sql(background_tasks=tasks,
        client=SimpleNamespace(session=session), settings=Settings(),
        file=UploadFile(filename='test.sql',file=BytesIO(b'SELECT 1')),project_id='501',upload_request_id='request-route12345',
        mode='auto_populate',source_table_hints='',target_table_hint='',workspace_context='',import_behavior='preview',
        sttm_id='',expected_target_table='',logical_target_key='',source_system_key='',known_tables='',session_lease=Mock()))
    assert response.status_code==202
    assert json.loads(response.body)['status']=='queued'
    assert len(db.rows)==1 and db.rows[0]['REQUEST_PAYLOAD']['sql_text']=='SELECT 1'
    forbidden.assert_not_called()
    assert len(tasks.tasks)==1
    assert session.statements[-1]=='COMMIT'


@pytest.mark.parametrize('fail_background',[False,True],ids=['ready','enrichment-fails'])
def test_worker_releases_prepare_lease_before_background_and_preserves_preview(monkeypatch,fail_background):
    from contextlib import contextmanager
    from app.routers import upload
    db=Database(); jobs=service(db); row=accept(jobs)
    db.rows[0]['REQUEST_PAYLOAD']={'sql_text':'SELECT 1','filename':'fixture.sql','options':{}}
    leases=[]
    @contextmanager
    def lease():
        assert not leases, 'A pool of size one must not require nested leases'
        leases.append(1)
        try: yield SimpleNamespace(session=Session(db))
        finally: leases.pop()
    observed=[]
    def background():
        with lease():
            observed.append(service(db).get(row['REQUEST_ID'],'501')['RESULT_PAYLOAD'])
            if fail_background: raise RuntimeError('background failed')
        return {'verification_status':'ready','learning_job_id':'new-job','learning_status':'queued','failures':[]}
    def prepare(**kwargs):
        assert kwargs['processing_generation']==row['PROCESSING_ID']
        kwargs['background_tasks'].add_task(background)
        return {'asset_id':'saved','learning_coverage':{}}
    monkeypatch.setattr(upload,'_prepare_sql_upload',prepare)
    upload._resume_sql_upload_job(session_lease=lease,settings=Settings(),request_id=row['REQUEST_ID'],project_id='501')
    saved=service(db).get(row['REQUEST_ID'],'501')
    assert observed[0]['asset_id']=='saved'  # Persisted before optional work starts.
    assert saved['RESULT_PAYLOAD']['asset_id']=='saved'
    assert saved['STATUS']==('failed' if fail_background else 'completed')
    assert not leases


def test_verification_continuation_reuses_learning_generation(monkeypatch):
    from contextlib import contextmanager
    from app.routers import upload
    db=Database(); jobs=service(db); row=accept(jobs)
    db.rows[0]['REQUEST_PAYLOAD']={'sql_text':'SELECT 1','filename':'fixture.sql','options':{}}
    @contextmanager
    def lease(): yield SimpleNamespace(session=Session(db))
    generations=[]
    def prepare(**kwargs):
        generations.append(kwargs['processing_generation'])
        kwargs['background_tasks'].add_task(lambda:{'verification_status':'incomplete' if len(generations)==1 else 'ready',
            'learning_job_id':'same-job','learning_status':'queued','failures':[]})
        return {'asset_id':'saved','learning_coverage':{}}
    monkeypatch.setattr(upload,'_prepare_sql_upload',prepare)
    for _ in range(2):
        upload._resume_sql_upload_job(session_lease=lease,settings=Settings(),request_id=row['REQUEST_ID'],project_id='501')
    saved=service(db).get(row['REQUEST_ID'],'501')
    assert saved['STATUS']=='completed'
    assert saved['RESULT_PAYLOAD']['learning_job_id']=='same-job'
    assert generations==[row['PROCESSING_ID']]*2


def test_learning_action_waits_for_this_upload_job_instead_of_reusing_old_failure(monkeypatch):
    import asyncio
    from fastapi import BackgroundTasks,HTTPException
    from unittest.mock import Mock
    from app.routers import upload
    jobs=Mock(); jobs.get.return_value={'RESULT_PAYLOAD':{'asset_id':'asset','learning_job_id':None}}
    monkeypatch.setattr(upload,'SqlUploadJobs',Mock(return_value=jobs))
    patterns=Mock(side_effect=AssertionError('Do not choose the latest failed asset job'))
    monkeypatch.setattr(upload,'TargetMappingPatternService',patterns)
    with pytest.raises(HTTPException) as error:
        asyncio.run(upload.trigger_learning(background_tasks=BackgroundTasks(),client=Mock(),agent_client=Mock(),
            settings=Settings(),asset_id='asset',project_id='501',approved_project_values='',upload_request_id='request-123456789'))
    assert error.value.status_code==409
    patterns.assert_not_called()


def test_learning_action_uses_exact_current_job_and_independent_lease(monkeypatch):
    import asyncio
    from fastapi import BackgroundTasks
    from unittest.mock import Mock
    from app.schema.fir_patterns import FIRLearningJobResponse
    from app.routers import upload
    jobs=Mock(); jobs.get.return_value={'RESULT_PAYLOAD':{'asset_id':'asset','learning_job_id':'new-job'}}
    monkeypatch.setattr(upload,'SqlUploadJobs',Mock(return_value=jobs))
    patterns=Mock(); patterns.get_job.return_value=FIRLearningJobResponse(learning_job_id='new-job',
        asset_id='asset',project_id='501',status='running')
    monkeypatch.setattr(upload,'TargetMappingPatternService',Mock(return_value=patterns))
    monkeypatch.setattr(upload,'enqueue_fir_document_event',Mock())
    client=Mock();client.session.sql.return_value.collect.return_value=[{'SQL_ASSET_ID':'asset','ATTRIBUTES':{}}]
    tasks=BackgroundTasks();lease=Mock()
    result=asyncio.run(upload.trigger_learning(background_tasks=tasks,client=client,agent_client=Mock(),
        settings=SimpleNamespace(fir_durable_jobs_v2=True),asset_id='asset',project_id='501',approved_project_values='',
        upload_request_id='request-123456789',session_lease=lease))
    assert result['learning_job_id']=='new-job'
    patterns.get_latest_job_for_asset.assert_not_called()
    assert tasks.tasks[0].func is upload._drain_fir_learning_on_lease
    assert tasks.tasks[0].kwargs['session_lease'] is lease


def test_fir_drain_continues_through_downstream_steps_after_all_patterns_complete():
    from unittest.mock import Mock
    from app.routers import upload
    from app.schema.fir_patterns import FIRLearningJobResponse

    patterns = Mock()
    patterns.process_learning_job.side_effect = [
        FIRLearningJobResponse(learning_job_id="job", status=status, progress=1.0,
                               work_items_by_status={"completed": count})
        for status, count in [("running", 26), ("running", 27), ("running", 28), ("completed", 29)]
    ]
    upload._drain_fir_learning_job(pattern_service=patterns, learning_job_id="job", worker_id="worker",
                                  settings=SimpleNamespace(fir_agent_max_patterns_per_batch=1))
    assert patterns.process_learning_job.call_count == 4


def test_same_browser_identity_across_callers_has_distinct_server_processing_identity():
    db=Database()
    alice=accept(service(db,'alice'))
    bob=accept(service(db,'bob'),options={'target':'different-context'})
    assert alice['REQUEST_ID']==bob['REQUEST_ID']
    assert alice['PROCESSING_ID']!=bob['PROCESSING_ID']


def test_processor_change_does_not_present_old_completed_work_as_current(monkeypatch):
    import app.core.sql_upload_jobs as module
    jobs=service(); row=accept(jobs); claimed=jobs.claim(row['REQUEST_ID'],'501')
    jobs.save(claimed,status='completed',result={'asset_id':'old-result'})
    saved=jobs.get(row['REQUEST_ID'],'501')
    monkeypatch.setattr(module,'PROCESSOR_VERSION','new-processor')
    public=jobs.public(saved)
    assert public['status']=='needs_reupload' and public['result'] is None
    assert saved['RESULT_PAYLOAD']['asset_id']=='old-result'
    newer=accept(jobs,'request-upgrade123')
    assert newer['PROCESSOR_VERSION']=='new-processor'
    assert 'reuse_request_id' not in newer['REQUEST_PAYLOAD']


def test_stale_worker_cannot_replace_newer_reference_evidence(monkeypatch):
    from app.core.fir_asset_resolver import FIRAssetTableResolver
    db=Database();jobs=service(db);row=accept(jobs);old=jobs.claim(row['REQUEST_ID'],'501')
    db.rows[0]['expired']=True
    new=jobs.claim(row['REQUEST_ID'],'501')
    references=[{'catalog_status':'available','semantic_status':'active'}]
    jobs.save(new,status='completed',result={'reference_enrichment':{'status':'ready'}})
    resolver=FIRAssetTableResolver(jobs.session,Settings())
    monkeypatch.setattr(resolver,'_persist_many',lambda **kwargs:references.__setitem__(slice(None),kwargs['items']))
    with pytest.raises(RuntimeError,match='Stale upload worker'):
        resolver.store_resolved(asset_id='asset',project_id='501',processing_generation=old['PROCESSING_ID'],
            publication_owner=old,items=[{'catalog_status':'lookup_failed'}])
    assert references==[{'catalog_status':'available','semantic_status':'active'}]
    assert jobs.get(row['REQUEST_ID'],'501')['STATUS']=='completed'
    assert not any('DELETE FROM' in query for query in jobs.session.statements)


def test_reference_publication_locks_current_worker_in_same_transaction(monkeypatch):
    from app.core.fir_asset_resolver import FIRAssetTableResolver
    db=Database();jobs=service(db);row=accept(jobs);current=jobs.claim(row['REQUEST_ID'],'501')
    resolver=FIRAssetTableResolver(jobs.session,Settings())
    published=[]
    monkeypatch.setattr(resolver,'_persist_many',lambda **kwargs:published.extend(kwargs['items']))
    resolver.store_resolved(asset_id='asset',project_id='501',processing_generation=current['PROCESSING_ID'],
        publication_owner=current,items=[{'catalog_status':'available'}])
    writes=jobs.session.statements
    begin=max(i for i,text in enumerate(writes)if text=='BEGIN TRANSACTION')
    assert 'PROCESSING_ID=? AND GENERATION=? AND LEASE_TOKEN=?' in writes[begin+1]
    assert 'DELETE FROM' in writes[begin+2]
    assert writes[-1]=='COMMIT' and published


def test_reference_route_refuses_legacy_guess_when_durable_snapshot_exists(monkeypatch):
    from app.routers import upload
    session=Session(Database())
    original=session.sql
    def sql(query,params=None):
        if query.startswith('SELECT REQUEST_ID'):
            assert 'REQUESTED_BY=CURRENT_USER()' in query and 'REQUESTED_ROLE=CURRENT_ROLE()' in query
            return SimpleNamespace(collect=lambda:[{'REQUEST_ID':'specific-request'}])
        assert 'ORDER BY CREATED_AT' not in query
        return original(query,params)
    session.sql=sql
    response=upload.get_sql_upload_references('asset',SimpleNamespace(session=session),Settings(),'501',None)
    assert response['status']=='request_identity_required' and not response['table_references']


def test_stale_optional_publication_is_rejected_before_callback():
    jobs=service();row=accept(jobs);old=jobs.claim(row['REQUEST_ID'],'501')
    jobs.session.db.rows[0]['expired']=True
    current=jobs.claim(row['REQUEST_ID'],'501')
    invoked=[]
    with pytest.raises(RuntimeError,match='Stale upload worker'):
        jobs.publish(old,lambda:invoked.append('stale'))
    jobs.publish(current,lambda:invoked.append('current'))
    assert invoked==['current']
    assert jobs.session.statements[-1]=='COMMIT'


def test_ready_preview_does_not_wait_for_reference_lookup_or_active_worker(monkeypatch):
    from app.routers import upload
    from fastapi import BackgroundTasks

    jobs = service()
    row = accept(jobs)
    claimed = jobs.claim(row['REQUEST_ID'], '501')
    initial = [{'raw_identifier': 'D.S.T', 'catalog_status': 'unknown'}]
    jobs.save(claimed, status='preview_ready', result={
        'asset_id': 'asset', 'import_preview': {'table_references': initial},
    })

    def blocked_lookup(*args):
        pytest.fail('Preview receipt attempted a separate reference query')

    monkeypatch.setattr(upload, 'get_sql_upload_references', blocked_lookup)
    tasks = BackgroundTasks()
    receipt = upload.get_sql_upload_request(
        row['REQUEST_ID'], tasks, SimpleNamespace(session=jobs.session), Settings(), '501', None,
    )
    assert receipt['result']['import_preview']['table_references'] == initial
    assert not tasks.tasks


def test_admission_configuration_failure_is_confirmed_rejection(monkeypatch):
    import asyncio
    from io import BytesIO
    from unittest.mock import Mock
    from fastapi import BackgroundTasks,UploadFile
    from app.routers import upload
    from snowflake.snowpark.exceptions import SnowparkSQLException
    job=Mock();job.accept.side_effect=SnowparkSQLException('missing dependency', sql_error_code=2003)
    monkeypatch.setattr(upload,'SqlUploadJobs',Mock(return_value=job))
    tasks=BackgroundTasks()
    response = asyncio.run(upload.upload_sql(background_tasks=tasks,client=Mock(),settings=Settings(),
            file=UploadFile(filename='simple.sql',file=BytesIO(b'SELECT 1')),project_id='501',upload_request_id='request-rejected12',
            mode='auto_populate',source_table_hints='',target_table_hint='',workspace_context='',import_behavior='preview',
            sttm_id='',expected_target_table='',logical_target_key='',source_system_key='',known_tables='',session_lease=Mock()))
    import json
    detail = json.loads(response.body)['detail']
    assert response.status_code == 503 and detail['accepted'] is False
    assert detail['code'] == 'sql_upload_dependency_unavailable'
    assert not tasks.tasks


def test_saved_upload_picker_returns_metadata_in_the_callers_project_and_mapping():
    from unittest.mock import Mock
    from app.routers import upload

    session = Mock()
    session.sql.return_value.collect.return_value = [{
        "REQUEST_ID": "saved-request", "FILENAME": "mapping.sql", "CREATED_AT": None, "COPY_NUMBER": 2,
    }]
    result = upload.list_saved_sql_uploads(SimpleNamespace(session=session), Settings(), "501", "mapping-1")
    query, binds = session.sql.call_args.args
    assert binds[0] == "501" and binds[-1] == "mapping-1"
    assert "REQUESTED_BY=CURRENT_USER()" in query
    assert "REQUESTED_ROLE=CURRENT_ROLE()" in query
    assert "RESULT_PAYLOAD:asset_id" in query
    assert "reuse_request_id" in query and "COPY_NUMBER" in query
    assert result == {"uploads": [{"request_id": "saved-request", "filename": "mapping (1).sql", "created_at": None}]}



def test_bootstrap_upgrades_existing_upload_table_before_seeding_admission():
    from scripts.bootstrap_sttm_metadata_infra import BASE_SQL_FILES

    snowflake = Path(__file__).resolve().parents[5] / "infra" / "snowflake"
    for name in ("create-table-ddl.sql", "sql_upload_recovery_v1.sql"):
        script = snowflake / name
        assert script in BASE_SQL_FILES
        sql = script.read_text()
        table = "__STTM_METADATA_NAMESPACE__.TBL_SQL_UPLOAD_REQUESTS"
        upgrade = sql.index(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS PROCESSING_ID")
        seed = sql.index(f"MERGE INTO {table}")
        assert upgrade < seed


def test_saved_upload_picker_lists_every_project_with_all():
    from unittest.mock import Mock
    from app.routers import upload

    session = Mock()
    session.sql.return_value.collect.return_value = [
        {"PROJECT_ID": 501, "REQUEST_ID": "r1", "FILENAME": "orders.sql", "CREATED_AT": None, "COPY_NUMBER": 1},
        {"PROJECT_ID": 502, "REQUEST_ID": "r2", "FILENAME": "orders.sql", "CREATED_AT": None, "COPY_NUMBER": 2},
    ]
    result = upload.list_saved_sql_uploads(SimpleNamespace(session=session), Settings(), "all", "")
    query, binds = session.sql.call_args.args
    # No project filter; still only the caller's own uploads, newest 30 per project.
    assert "request.PROJECT_ID=?" not in query and len(binds) == 2 and binds[-1] == ""
    assert "REQUESTED_BY=CURRENT_USER()" in query and "REQUESTED_ROLE=CURRENT_ROLE()" in query
    assert "PARTITION BY request.PROJECT_ID, LOWER(" in query and "<= 30" in query
    assert result == {"uploads": [
        {"project_id": "501", "request_id": "r1", "filename": "orders.sql", "created_at": None},
        {"project_id": "502", "request_id": "r2", "filename": "orders (1).sql", "created_at": None},
    ]}
