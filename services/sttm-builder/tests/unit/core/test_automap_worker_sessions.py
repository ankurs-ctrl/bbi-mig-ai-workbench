"""Worker batches own independent sessions without locking foreground requests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Lock
from types import SimpleNamespace
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api import deps as api_deps
from app.auto_mapping_worker import deps as worker_deps
from app.core.config import Settings, get_settings
from app.core.warehouse_routing import WarehouseWorkload


def app_fixture(monkeypatch):
    app = FastAPI()
    worker_deps.install_worker_session_dependencies(app)
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, LOCAL_DEV_AUTH_ENABLED=True)
    monkeypatch.setattr(api_deps, '_default_role_for_principal',
                        lambda request, settings: request.headers['x-test-role'])
    opened, closed = [], []
    lock = Lock()
    @contextmanager
    def lease(settings, token, role, workload, **options):
        with lock:
            client = SimpleNamespace(identity=len(opened), token=token, role=role)
            opened.append((client, workload, options))
        try:
            yield client
        finally:
            closed.append(client.identity)
    monkeypatch.setattr(worker_deps, 'caller_write_lease', lease)
    return app, opened, closed


def test_concurrent_batches_share_within_request_and_isolate_between_requests(monkeypatch):
    app, opened, closed = app_fixture(monkeypatch)
    barrier = Barrier(2, timeout=5)
    @app.get('/worker')
    def worker(control: Annotated[object, Depends(api_deps.get_snowflake_client)],
               agent: Annotated[object, Depends(api_deps.get_agent_snowflake_client)]):
        assert control is agent
        barrier.wait()
        return {'identity': control.identity, 'role': control.role}
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(client.get, '/worker', headers={
            'sf-context-current-user-token': f'isolated-test-token-{index}',
            'x-test-role': f'TEST_ROLE_{index}'}) for index in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert all(result.status_code == 200 for result in results)
    assert len({result.json()['identity'] for result in results}) == 2
    assert len(opened) == 2 and sorted(closed) == [0, 1]
    assert {entry[0].token for entry in opened} == {'isolated-test-token-0', 'isolated-test-token-1'}
    assert {entry[0].role for entry in opened} == {'TEST_ROLE_0', 'TEST_ROLE_1'}
    assert all(workload == WarehouseWorkload.AUTOMAP and options['reusable'] is False
               for _, workload, options in opened)
    foreground = FastAPI()
    assert not foreground.dependency_overrides


def test_worker_failure_releases_its_session(monkeypatch):
    app, opened, closed = app_fixture(monkeypatch)
    @app.get('/worker')
    def worker(control: Annotated[object, Depends(api_deps.get_snowflake_client)]):
        raise RuntimeError('Synthetic worker failure')
    with TestClient(app, raise_server_exceptions=False) as client:
        result = client.get('/worker', headers={'x-test-role': 'TEST_ROLE'})
    assert result.status_code == 500
    assert len(opened) == 1 and closed == [0]


def test_local_heartbeat_uses_a_separate_bounded_pool_when_dispatchers_hold_their_leases(monkeypatch):
    from app.core import auto_mapping_proxy as module
    from app.core.auto_mapping_proxy import AutoMappingProxyClient
    pools = {}
    class Pool:
        active = 0
        @contextmanager
        def lease(self):
            assert self.active < 2
            self.active += 1
            try:
                yield SimpleNamespace(session=SimpleNamespace(sql=lambda *a, **k:
                    SimpleNamespace(collect=lambda: [[1]])))
            finally:
                self.active -= 1
    def pool(settings, role, workload, *, purpose='request', maximum=2):
        assert maximum == 2
        return pools.setdefault(purpose, Pool())
    monkeypatch.setattr(module, 'get_local_transaction_pool', pool)
    monkeypatch.setitem(module._AUTO_MAP_JOBS, 'heartbeat-test', {'dispatcher_lease_owner': 'owned-lease'})
    proxy = AutoMappingProxyClient(Settings(_env_file=None, LOCAL_DEV_AUTH_ENABLED=True))
    first = proxy._open_job_client({})
    second = proxy._open_job_client({})
    try:
        assert pools['request'].active == 2
        assert proxy._renew_job_lease('heartbeat-test', headers={}) is True
        assert pools['heartbeat'].active == 0
        assert pools['request'].active == 2
    finally:
        first.close(); second.close()


def test_job_total_time_includes_previous_dispatch_attempts():
    import time
    from datetime import datetime, timedelta, timezone
    from app.core.auto_mapping_proxy import _job_timings_ms
    record = {'created_at': (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()}
    measured = _job_timings_ms(record, time.perf_counter() - 2)
    assert measured['total'] >= 30000
    assert 1900 <= measured['execution_attempt'] < 3000
