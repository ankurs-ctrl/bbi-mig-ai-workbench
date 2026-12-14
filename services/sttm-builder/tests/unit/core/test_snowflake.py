import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.core.config import Settings


@pytest.mark.parametrize("connector", [False, True])
def test_local_auth_singleflight_does_not_block_another_workload(monkeypatch, connector):
    from app.core import snowflake as module
    from app.core.warehouse_routing import WarehouseWorkload
    started, release = threading.Event(), threading.Event()
    creations = []
    monkeypatch.setattr(module, "_LOCAL_CLIENT_CACHE", {})
    monkeypatch.setattr(module, "_LOCAL_CONNECTOR_CACHE", {})
    monkeypatch.setattr(module, "_LOCAL_CLIENT_LAST_VALIDATED", {})
    monkeypatch.setattr(module, "_LOCAL_CONNECTOR_LAST_VALIDATED", {})
    monkeypatch.setattr(module, "_LOCAL_CLIENT_KEY_LOCKS", {})
    monkeypatch.setattr(module, "_LOCAL_CONNECTOR_KEY_LOCKS", {})
    settings = Settings(_env_file=None, local_dev_auth_enabled=True,
                        snowflake_user="test", snowflake_password="test",
                        snowflake_session_healthcheck_interval_seconds=0)
    def construct(*args, **kwargs):
        workload = kwargs.get("workload")
        creations.append(workload)
        if workload == WarehouseWorkload.AUTOMAP:
            started.set()
            assert release.wait(3)
        return SimpleNamespace(workload=workload)
    if connector:
        monkeypatch.setattr(module, "_direct_connection_kwargs", lambda settings, role, workload: {"workload": workload})
        monkeypatch.setattr(module.snowflake.connector, "connect", construct)
        get = module.get_local_cached_connector
    else:
        monkeypatch.setattr(module, "SnowflakeClient", construct)
        get = module.get_local_cached_client
    with ThreadPoolExecutor(max_workers=3) as executor:
        slow = executor.submit(get, settings, workload=WarehouseWorkload.AUTOMAP)
        assert started.wait(1)
        same = executor.submit(get, settings, workload=WarehouseWorkload.AUTOMAP)
        fast = executor.submit(get, settings, workload=WarehouseWorkload.CONTROL)
        try:
            assert fast.result(timeout=1).workload == WarehouseWorkload.CONTROL
        finally:
            release.set()
        assert slow.result() is same.result()
    assert creations.count(WarehouseWorkload.AUTOMAP) == 1


def test_local_same_key_wait_is_bounded(monkeypatch):
    from app.core import snowflake as module
    lock = threading.Lock()
    lock.acquire()
    monkeypatch.setattr(module, "_LOCAL_SESSION_WAIT_SECONDS", 0.01)
    try:
        with pytest.raises(module.SnowflakeConnectionError, match="initialization is still in progress"):
            with module._local_session_singleflight("key", {"key": lock}, threading.Lock()):
                pytest.fail("Must not run a second authentication")
    finally:
        lock.release()

from app.core.snowflake import get_user_connection


def test_rest_snowflake_host_uses_public_oauth_endpoint_over_internal_host() -> None:
    settings = Settings(
        _env_file=None,
        snowflake_host="internal-host.snowflakecomputing.internal",
        snowflake_oauth_token_url="https://public-account.snowflakecomputing.com/oauth/token-request",
    )

    assert settings.resolved_snowflake_host == "internal-host.snowflakecomputing.internal"
    assert settings.rest_snowflake_host == "public-account.snowflakecomputing.com"


def test_get_user_connection_uses_direct_credentials_in_local_dev(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def _connect(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("app.core.snowflake.snowflake.connector.connect", _connect)

    settings = Settings(
        _env_file=None,
        local_dev_auth_enabled=True,
        snowflake_account="org-account",
        snowflake_host="org-account.snowflakecomputing.com",
        snowflake_user="DEV_USER",
        snowflake_password="secret",
        snowflake_role="WORKBENCH_PUBLISHER",
        snowflake_warehouse="DEV_WH",
        snowflake_database="DEV_DB",
        snowflake_schema="PUBLIC",
    )

    get_user_connection("", settings)

    assert captured["account"] == "org-account"
    assert captured["user"] == "DEV_USER"
    assert captured["password"] == "secret"
    assert captured["role"] == "WORKBENCH_PUBLISHER"
    assert "token" not in captured
