from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from app.core.config import Settings
from app.core.exceptions import DelegatedSessionRequired
from app.agent_runs.models import AgentActor, RunCreateRequest, RunStatus, RunAnswerRequest
from app.agent_runs.repository import InMemoryAgentRunRepository
from app.agent_runs.service import AgentRunService, RunAuthorizationError
from app.agent_runs.worker import AgentWorker


@pytest.fixture
def local_auth(monkeypatch):
    from app.auth.persona import resolver
    from app.agent_runs.routing import local_run_scope

    settings = Settings(_env_file=None, APP_ENV='local', LOCAL_DEV_AUTH_ENABLED=True,
        LOCAL_DEV_BYPASS_METADATA=False, AUTH_MODE='ingress_headers',
        SPCS_EXECUTE_AS_CALLER_ENABLED=True, LOCAL_DEEP_ROUTE_ID='test-local-route',
        LOCAL_DEEP_APP_USER_ID='1', LOCAL_DEEP_TENANT_ID='default',
        SNOWFLAKE_USER='ALICE', SNOWFLAKE_ROLE='ROLE', MIGRATION_AGENT_ENABLED=True)
    principal = SimpleNamespace(user_id=1, snowflake_user='ALICE', snowflake_role='ROLE',
        auth_source='local_dev', oauth_session_id=None, permissions=SimpleNamespace(can_edit=True))
    resolve = Mock(return_value=principal)
    monkeypatch.setattr(resolver, 'resolve_and_upsert', resolve)
    monkeypatch.setattr(AgentRunService, '_wake_workers', lambda self: None)
    current = actor(None).model_copy(update={'auth_source': 'local_dev'})
    return settings, local_run_scope(settings), current, principal, resolve


def test_create_uses_only_server_actor_and_route_not_client_markers(local_auth):
    settings, scope, current, principal, resolve = local_auth
    repo = InMemoryAgentRunRepository(local_scope=scope)
    service = AgentRunService(repo, settings=settings)
    request = RunCreateRequest.model_validate({'prompt': 'Inspect metadata',
        'actor': {'auth_source': 'local_dev', 'local_route_id': 'forged'},
        'local_route_id': 'forged', 'page_context': {'auth_source': 'local_dev', 'local_route_id': 'forged'}})
    remote_repo = InMemoryAgentRunRepository()
    remote = AgentRunService(remote_repo).create_run(request, actor())
    assert remote.actor.auth_source is None and remote.actor.local_route_id is None
    assert remote_repo.acquire_lease('remote', 30).run_id == remote.run_id
    run = service.create_run(request, current)
    assert run.actor.local_route_id == scope.route_id and run.actor.auth_source == 'local_dev'
    assert repo.acquire_lease('local', 30).run_id == run.run_id
    resolve.assert_called_once()
    assert resolve.call_args.args[0]['snowflake_user_token'] == ''


@pytest.mark.parametrize('change', [
    {'app_user_id': 'other'}, {'tenant_id': 'foreign'}, {'effective_role': 'OTHER'},
    {'snowflake_username': 'BOB'}, {'auth_source': 'custom_oauth'}, {'auth_source': None},
    {'delegation_ref': 'oauth'}, {'local_route_id': 'other-route'}, {'actor_type': 'service'},
])
def test_local_creation_rejects_foreign_or_untrusted_actor(local_auth, change):
    settings, scope, current, principal, resolve = local_auth
    repo = InMemoryAgentRunRepository(local_scope=scope)
    with pytest.raises(RunAuthorizationError):
        AgentRunService(repo, settings=settings).create_run(
            RunCreateRequest(prompt='Inspect metadata'), current.model_copy(update=change))
    assert not repo._runs


@pytest.mark.parametrize('change', [
    {'local_dev_bypass_metadata': True}, {'local_deep_route_id': ''},
    {'local_deep_app_user_id': ''}, {'app_env': 'dev'},
    {'spcs_execute_as_caller_enabled': False}, {'auth_mode': 'custom_oauth'},
])
def test_unsafe_local_configuration_is_denied(local_auth, change):
    settings, scope, current, principal, resolve = local_auth
    with pytest.raises(RunAuthorizationError):
        AgentRunService(InMemoryAgentRunRepository(), settings=settings.model_copy(update=change)).create_run(
            RunCreateRequest(prompt='Inspect metadata'), current)


@pytest.mark.parametrize('field,value', [
    ('user_id', 2), ('snowflake_user', 'BOB'), ('snowflake_role', 'OTHER'),
    ('auth_source', 'custom_oauth'), ('oauth_session_id', 'unexpected'), ('tenant_id', 'foreign'),
])
def test_fresh_direct_identity_must_match_cached_principal(local_auth, field, value):
    settings, scope, current, principal, resolve = local_auth
    setattr(principal, field, value)
    with pytest.raises(RunAuthorizationError):
        AgentRunService(InMemoryAgentRunRepository(), settings=settings).create_run(
            RunCreateRequest(prompt='Inspect metadata'), current)


def test_fresh_persona_revocation_denies_local_queue(local_auth):
    settings, scope, current, principal, resolve = local_auth
    principal.permissions.can_edit = False
    with pytest.raises(RunAuthorizationError):
        AgentRunService(InMemoryAgentRunRepository(), settings=settings).create_run(
            RunCreateRequest(prompt='Inspect metadata'), current)


def local_paused(local_auth, *, legacy=False):
    settings, scope, current, principal, resolve = local_auth
    repo = InMemoryAgentRunRepository(local_scope=scope)
    service = AgentRunService(repo, settings=settings)
    run = service.create_run(RunCreateRequest(prompt='Inspect metadata'), current)
    run.checkpoint_id = 'saved-checkpoint'
    run.mapping_manifest = [{'plan_id': 'original-plan'}]
    if legacy:
        run.actor = run.actor.model_copy(update={'auth_source': None, 'local_route_id': None})
    repo.save_run(run)
    question = service.create_question(run, category='authentication_required',
        question='Sign in again', safe_summary='Authentication required',
        choices=[{'choice_id': 'resume_after_sign_in', 'label': 'Resume run'}])
    run = repo.get_run(run.run_id)
    return repo, service, run, question, current


def answer_request(question):
    return RunAnswerRequest(review_item_id=question.review_item_id, choice_id='resume_after_sign_in')


def test_local_answer_revalidates_and_preserves_same_run_plan_checkpoint(local_auth):
    repo, service, run, question, current = local_paused(local_auth)
    resolve = local_auth[-1]
    resolve.reset_mock()
    resumed = service.answer(run.run_id, answer_request(question), current)
    assert resumed.run_id == run.run_id and len(repo._runs) == 1
    assert resumed.status is RunStatus.QUEUED and resumed.actor.delegation_ref is None
    assert resumed.checkpoint_id == run.checkpoint_id and resumed.checkpoint_thread_id == run.checkpoint_thread_id
    assert resumed.mapping_manifest == run.mapping_manifest
    resolve.assert_called_once()
    assert repo.acquire_lease('local', 30).run_id == run.run_id
    service.answer(run.run_id, answer_request(question), current)
    assert len(repo.list_events_by_type(run.run_id, {'run.question.answered'})) == 1


def test_adopted_run_executes_same_checkpoint_with_original_business_answer(local_auth):
    from datetime import UTC, datetime
    from app.agent_runs.models import AgentReviewItem, ReviewItemStatus
    from app.agent_runtime.interface import RuntimeResult
    repo, service, run, question, current = local_paused(local_auth, legacy=True)
    run.started_at = datetime.now(UTC)
    run.current_step_id = 'original-step'
    repo.save_run(run)
    question.step_id = run.current_step_id
    repo.save_review_item(question)
    repo.save_review_item(AgentReviewItem(review_item_id='business-question', run_id=run.run_id,
        step_id=run.current_step_id, category='source_research_choice', question='Choose scope',
        safe_summary='Choose scope', status=ReviewItemStatus.ANSWERED,
        answer='{"decision":"original-business-answer"}', answered_at=datetime.now(UTC)))
    service.settings.local_deep_run_ids = run.run_id
    service.answer(run.run_id, answer_request(question), current)
    seen = []
    class Runtime:
        def invoke(self, invocation):
            seen.append(invocation)
            return RuntimeResult(status='COMPLETED', safe_summary='Done', assistant_message='Done',
                workflow_state={'status': 'COMPLETED'})
    worker = AgentWorker(repo, None, worker_id='local-worker',
        runtime_factory=lambda run: (Runtime(), lambda: None))
    assert worker.run_once()
    # Answer-driven continuation uses resume_value; is_resume is reserved
    # by the existing runtime contract for continuation without an answer.
    assert len(seen) == 1 and not seen[0].is_resume
    assert seen[0].run_id == run.run_id
    assert seen[0].thread_id == run.checkpoint_thread_id
    assert seen[0].resume_value == {'decision': 'original-business-answer'}
    assert len(repo._runs) == 1


def test_exact_allowlisted_legacy_adoption_only_on_normal_answer(local_auth):
    repo, service, run, question, current = local_paused(local_auth, legacy=True)
    # An allowlist is not a worker-claim override and a client marker is not adoption.
    service.settings.local_deep_run_ids = run.run_id + '-suffix'
    run.request.page_context.update(auth_source='local_dev', local_route_id=local_auth[1].route_id)
    repo.save_run(run)
    with pytest.raises(RunAuthorizationError):
        service.answer(run.run_id, answer_request(question), current)
    assert repo.get_review_item(run.run_id, question.review_item_id).status.value == 'OPEN'
    assert repo.get_run(run.run_id).actor.local_route_id is None
    queued = run.model_copy(update={'status': RunStatus.QUEUED})
    repo.save_run(queued)
    service.settings.local_deep_run_ids = run.run_id
    assert repo.acquire_lease('local', 30) is None
    repo.save_run(run)
    adopted = service.answer(run.run_id, answer_request(question), current)
    assert adopted.actor.local_route_id == local_auth[1].route_id
    assert adopted.checkpoint_id == 'saved-checkpoint'
    assert repo.acquire_lease('local', 30).run_id == run.run_id


@pytest.mark.parametrize('change', [
    {'app_user_id': 'other'}, {'tenant_id': 'foreign'}, {'effective_role': 'OTHER'},
    {'snowflake_username': 'BOB'}, {'auth_source': None}, {'delegation_ref': 'oauth'},
])
def test_local_answer_rejects_owner_tenant_role_and_auth_mismatch(local_auth, change):
    repo, service, run, question, current = local_paused(local_auth)
    with pytest.raises(RunAuthorizationError):
        service.answer(run.run_id, answer_request(question), current.model_copy(update=change))
    assert repo.get_run(run.run_id).status is RunStatus.AWAITING_INPUT
    assert repo.get_review_item(run.run_id, question.review_item_id).status.value == 'OPEN'


@pytest.mark.parametrize('change', [
    {'delegation_ref': 'old-oauth'}, {'auth_source': 'custom_oauth'},
    {'auth_source': 'ingress_headers'}, {'local_route_id': 'foreign-route'},
])
def test_allowlist_cannot_convert_remote_or_foreign_route_to_local(local_auth, change):
    repo, service, run, question, current = local_paused(local_auth, legacy=True)
    run.actor = run.actor.model_copy(update=change)
    repo.save_run(run)
    service.settings.local_deep_run_ids = run.run_id
    with pytest.raises(RunAuthorizationError):
        service.answer(run.run_id, answer_request(question), current)
    assert repo.get_run(run.run_id).status is RunStatus.AWAITING_INPUT


def test_remote_api_cannot_rebind_local_run_to_oauth(local_auth):
    repo, service, run, question, current = local_paused(local_auth)
    with pytest.raises(RunAuthorizationError):
        AgentRunService(repo).answer(run.run_id, answer_request(question), actor('fresh-oauth'))


def test_local_resume_retains_checkpoint_and_cannot_bypass_question(local_auth):
    from app.agent_runs.models import RunResumeRequest
    from app.agent_runs.service import RunConflictError
    repo, service, run, question, current = local_paused(local_auth, legacy=True)
    service.settings.local_deep_run_ids = run.run_id
    request = RunResumeRequest(expected_revision=run.run_revision, idempotency_key='resume')
    with pytest.raises(RunConflictError, match='pending decision'):
        service.resume(run.run_id, request, current)
    run.status = RunStatus.NEEDS_REVIEW
    repo.save_run(run)
    resumed = service.resume(run.run_id, request, current)
    assert resumed.status is RunStatus.QUEUED and resumed.run_id == run.run_id
    assert resumed.actor.local_route_id == local_auth[1].route_id
    assert resumed.checkpoint_id == run.checkpoint_id and resumed.mapping_manifest == run.mapping_manifest
    assert service.resume(run.run_id, request, current).resume_attempt == 1


def test_both_api_actor_builders_use_principal_not_request_marker(monkeypatch):
    import app.api  # Initialize routers through the application's normal import order.
    from app.routers import agent_runs, assistant_conversations
    principal = SimpleNamespace(user_id=1, snowflake_user='ALICE', snowflake_role='ROLE',
        auth_source='custom_oauth', oauth_session_id='server-session')
    request = SimpleNamespace(headers={'auth_source': 'local_dev', 'local_route_id': 'forged'})
    for module in (agent_runs, assistant_conversations):
        monkeypatch.setattr(module, 'get_current_principal', lambda request: principal)
    for current in (agent_runs._actor(request), assistant_conversations._identity(request)[2]):
        assert current.auth_source == 'custom_oauth'
        assert current.local_route_id is None
        assert current.delegation_ref == 'server-session'


def test_routing_metadata_preserves_legacy_request_idempotency_digest():
    import hashlib
    import json
    from app.agent_runs.models import request_hash
    request = RunCreateRequest(prompt='Inspect')
    current = actor()
    legacy_actor = {'app_user_id': '1', 'snowflake_username': 'ALICE', 'tenant_id': 'default',
        'effective_role': 'ROLE', 'actor_type': 'user', 'delegation_ref': 'old'}
    expected = hashlib.sha256(json.dumps({'request': request.model_dump(mode='json'), 'actor': legacy_actor},
        sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    assert request_hash(request, current) == expected
    assert request_hash(request, current.model_copy(update={'auth_source': 'custom_oauth'})) == expected


@pytest.mark.parametrize('change', [
    {'app_user_id': 'other'}, {'tenant_id': 'foreign'}, {'effective_role': 'OTHER'},
    {'snowflake_username': 'BOB'}, {'auth_source': 'custom_oauth'},
])
def test_local_resume_rejects_foreign_identity(local_auth, change):
    from app.agent_runs.models import RunResumeRequest
    repo, service, run, question, current = local_paused(local_auth)
    run.status = RunStatus.NEEDS_REVIEW
    repo.save_run(run)
    with pytest.raises(RunAuthorizationError):
        service.resume(run.run_id, RunResumeRequest(expected_revision=run.run_revision,
            idempotency_key='resume'), current.model_copy(update=change))
    assert repo.get_run(run.run_id).status is RunStatus.NEEDS_REVIEW


def test_answer_checks_fresh_identity_again_and_rolls_back_adoption_on_cas_conflict(local_auth, monkeypatch):
    from app.agent_runs.service import RunConflictError
    repo, service, run, question, current = local_paused(local_auth, legacy=True)
    service.settings.local_deep_run_ids = run.run_id
    principal = local_auth[3]
    principal.snowflake_role = 'REVOKED'
    with pytest.raises(RunAuthorizationError):
        service.answer(run.run_id, answer_request(question), current)
    principal.snowflake_role = 'ROLE'
    monkeypatch.setattr(repo, 'save_run_if_current', Mock(side_effect=RunConflictError('changed')))
    with pytest.raises(RunConflictError):
        service.answer(run.run_id, answer_request(question), current)
    assert repo.get_run(run.run_id).actor.local_route_id is None
    assert repo.get_run(run.run_id).status is RunStatus.AWAITING_INPUT
    assert repo.get_review_item(run.run_id, question.review_item_id).status.value == 'OPEN'


def test_operational_factory_uses_only_service_token_in_custom_oauth(monkeypatch):
    from app.core import snowflake as sf
    session=Mock();builder=Mock();builder.configs.return_value.create.return_value=session
    monkeypatch.setattr(sf,'Session',SimpleNamespace(builder=builder))
    monkeypatch.setattr(sf,'get_service_token',lambda:'mounted-service-token')
    monkeypatch.setattr(sf,'_caller_oauth_attempts',Mock(side_effect=AssertionError('caller authentication used for housekeeping')))
    settings=Settings(_env_file=None,AUTH_MODE='custom_oauth',LOCAL_DEV_AUTH_ENABLED=False,
        SNOWFLAKE_ACCOUNT='test',SNOWFLAKE_DATABASE='DB',SNOWFLAKE_SCHEMA='META')
    client=sf.SnowflakeClient.for_service(settings)
    args=builder.configs.call_args.args[0]
    assert args['authenticator']=='oauth' and args['token']=='mounted-service-token'
    assert 'role' not in args and 'password' not in args
    assert client.session is session


def test_service_token_failure_cannot_fall_back_to_user_or_pat(monkeypatch):
    from app.core import snowflake as sf
    monkeypatch.setattr(sf,'get_service_token',Mock(side_effect=sf.SnowflakeConnectionError('No service token')))
    monkeypatch.setattr(sf,'_direct_connection_kwargs',Mock(side_effect=AssertionError('unexpected PAT fallback')))
    with pytest.raises(sf.SnowflakeConnectionError):
        sf.SnowflakeClient.for_service(Settings(_env_file=None,AUTH_MODE='custom_oauth',LOCAL_DEV_AUTH_ENABLED=False))


def actor(session='old'):
    return AgentActor(app_user_id='1',snowflake_username='ALICE',effective_role='ROLE',delegation_ref=session)


def paused():
    repo=InMemoryAgentRunRepository();service=AgentRunService(repo)
    run=service.create_run(RunCreateRequest(prompt='Inspect metadata'),actor())
    factory=Mock(side_effect=DelegatedSessionRequired('Expired user login'))
    worker=AgentWorker(repo,None,worker_id='worker',runtime_factory=factory)
    assert worker.run_once()
    stored=repo.get_run(run.run_id)
    assert stored.status is RunStatus.AWAITING_INPUT
    assert stored.error_code=='authentication_required'
    assert stored.model_calls_used==0
    assert repo.acquire_lease('second',30) is None
    item=repo.list_review_items(run.run_id)[0]
    assert item.category=='authentication_required'
    return repo,service,stored,item


def test_expiry_pauses_and_authenticated_same_user_can_rebind_without_new_run():
    repo,service,run,item=paused()
    resumed=service.answer(run.run_id,RunAnswerRequest(review_item_id=item.review_item_id,
        choice_id='resume_after_sign_in',idempotency_key='new-login'),actor('fresh-session'))
    assert resumed.status is RunStatus.QUEUED
    assert resumed.run_id==run.run_id and resumed.actor.delegation_ref=='fresh-session'
    assert resumed.error_code is None and resumed.safe_error is None
    assert resumed.checkpoint_thread_id==run.checkpoint_thread_id


def test_reauthentication_cannot_switch_owner_or_reuse_missing_session():
    repo,service,run,item=paused()
    for current in [actor(None),actor('fresh').model_copy(update={'app_user_id':'other'}),
                    actor('fresh').model_copy(update={'effective_role':'OTHER'}),
                    actor('fresh').model_copy(update={'snowflake_username':'BOB'})]:
        with pytest.raises(RunAuthorizationError):
            service.answer(run.run_id,RunAnswerRequest(review_item_id=item.review_item_id,
                choice_id='resume_after_sign_in',idempotency_key='attack'),current)
    assert repo.get_run(run.run_id).status is RunStatus.AWAITING_INPUT
    assert repo.get_run(run.run_id).actor.delegation_ref=='old'


def test_boundary_checks_pause_on_revocation_and_do_not_refresh_or_fall_back(monkeypatch):
    from datetime import datetime,timedelta,UTC
    from app.auth import custom_oauth as oauth
    state={'active':True,'token':'original'}
    record=SimpleNamespace(is_active=True,snowflake_user='ALICE',snowflake_role='ROLE',
        access_token_expires_at=datetime.now(UTC)+timedelta(hours=1))
    lookup=Mock(side_effect=lambda *a:record if state['active'] else None)
    monkeypatch.setattr(oauth,'_session_select_row',lookup)
    monkeypatch.setattr(oauth,'decrypt_access_token',lambda *a:state['token'])
    refresh=Mock();monkeypatch.setattr(oauth,'_refresh_tokens',refresh)
    guard=oauth.delegated_session_guard('session','ALICE','ROLE','original',None,interval_seconds=0)
    guard();state['active']=False
    with pytest.raises(DelegatedSessionRequired):guard()
    refresh.assert_not_called()
    state['active']=True;state['token']='rotated'
    from app.core.exceptions import DelegatedCredentialsRotated
    with pytest.raises(DelegatedCredentialsRotated):guard()
    refresh.assert_not_called()


def test_mid_run_authentication_checkpoint_is_not_sent_as_business_resume_input():
    from datetime import datetime,UTC
    from app.agent_runtime.interface import RuntimeResult
    repo=InMemoryAgentRunRepository();service=AgentRunService(repo)
    run=service.create_run(RunCreateRequest(prompt='Explain the selected metadata'),actor())
    run.started_at=datetime.now(UTC);run.checkpoint_thread_id='retained-checkpoint'
    repo.save_run(run)
    worker=AgentWorker(repo,None,worker_id='worker',runtime_factory=Mock(side_effect=DelegatedSessionRequired('expired')))
    assert worker.run_once()
    paused_run=repo.get_run(run.run_id);item=repo.list_review_items(run.run_id)[0]
    service.answer(run.run_id,RunAnswerRequest(review_item_id=item.review_item_id,choice_id='resume_after_sign_in'),actor('fresh'))
    seen=[]
    class Runtime:
        def invoke(self,invocation):
            seen.append(invocation)
            return RuntimeResult(status='COMPLETED',safe_summary='Done',assistant_message='Done',workflow_state={'status':'COMPLETED'})
    next_worker=AgentWorker(repo,None,worker_id='worker-two',runtime_factory=lambda current:(Runtime(),lambda:None))
    assert next_worker.run_once()
    assert len(seen)==1 and seen[0].is_resume
    assert seen[0].resume_value is None and seen[0].thread_id=='retained-checkpoint'
    assert 'resume_after_sign_in' not in str(seen[0].workflow_input)


def test_rotated_credentials_requeue_same_checkpoint_without_business_question():
    from datetime import datetime,UTC
    from app.core.exceptions import DelegatedCredentialsRotated
    from app.agent_runtime.interface import RuntimeResult
    repo=InMemoryAgentRunRepository();service=AgentRunService(repo)
    run=service.create_run(RunCreateRequest(prompt='Inspect current selected tables'),actor())
    run.started_at=datetime.now(UTC);run.checkpoint_thread_id='same-checkpoint';run.model_calls_used=2;run.tool_calls_used=3
    repo.save_run(run)
    cleaned=[]
    class RotatingRuntime:
        def invoke(self, invocation):raise DelegatedCredentialsRotated('new caller token')
        def usage_snapshot(self):return (2,3)
        def budget_snapshot(self):return {'elapsed_seconds':12,'category_snowflake_queries':3}
    worker=AgentWorker(repo,None,worker_id='worker',runtime_factory=lambda current:(RotatingRuntime(),lambda:cleaned.append(True)))
    assert worker.run_once()
    saved=repo.get_run(run.run_id)
    assert saved.status is RunStatus.QUEUED and saved.checkpoint_thread_id=='same-checkpoint'
    assert saved.model_calls_used==2 and saved.tool_calls_used==3 and saved.elapsed_seconds_used==12
    assert cleaned==[True] and not repo.list_review_items(run.run_id)
    seen=[]
    class FreshRuntime:
        def invoke(self, invocation):
            seen.append(invocation)
            return RuntimeResult(status='COMPLETED',safe_summary='Done',assistant_message='Done',workflow_state={'status':'COMPLETED'})
    assert AgentWorker(repo,None,worker_id='next',runtime_factory=lambda current:(FreshRuntime(),lambda:None)).run_once()
    assert seen[0].is_resume and seen[0].thread_id=='same-checkpoint' and seen[0].resume_value is None
