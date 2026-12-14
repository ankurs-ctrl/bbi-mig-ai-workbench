import asyncio
from contextlib import contextmanager
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.api import deps
from app.auth import dependencies as auth
from app.core.config import Settings
from app.routers import notifications
from app.routers.notifications import _format_recommendations


_ROUTES = [
    pytest.param("POST", "/recommendations/evaluate", {
        "workspace_context": {"captured_at": "2026-10-28T00:00:00"},
        "include_search_fallback": False,
    }, id="evaluate"),
    pytest.param("GET", "/recommendations?context_key=ctx-test", None, id="list"),
    pytest.param("GET", "/recommendations/rec-test", None, id="detail"),
    pytest.param("POST", "/recommendations/rec-test/outcomes", {
        "outcome_type": "shown", "user_id": "SPOOFED",
    }, id="outcome"),
    pytest.param("POST", "/recommendations/outcomes/batch", {
        "items": [{"recommendation_id": "rec-test", "user_id": "SPOOFED"}],
    }, id="batch"),
    pytest.param("GET", "/notifications/pending?context_key=ctx-test", None, id="pending"),
]


@pytest.fixture
def notification_app(monkeypatch):
    """Keep the real routes, auth dependency and yield lifecycle; fake only I/O."""
    events = []
    statements = []
    state = SimpleNamespace(block=None, fail=False, denied=False, user="ALICE", role="CALLER_ROLE")
    settings = Settings(
        _env_file=None, auth_mode="custom_oauth", local_dev_auth_enabled=False,
        snowflake_write_lease_pool_v1=True, backend_read_cache_v1=False,
        auth_principal_cache_ttl_seconds=0,
        snowflake_database="TEST_DB", snowflake_schema="TEST_SCHEMA",
    )

    def extract_context(request, settings):
        events.append("authenticate")
        if state.denied:
            raise HTTPException(status_code=401, detail="OAuth session revoked")
        return {"snowflake_user": state.user, "snowflake_role": state.role}

    def resolve(context, settings):
        return SimpleNamespace(
            user_id=7, snowflake_user=context["snowflake_user"],
            snowflake_role=context["snowflake_role"],
            auth_source="custom_oauth", snowflake_user_token="caller-token",
        )

    class Session:
        def sql(self, statement):
            statements.append(statement)

            def collect():
                assert "acquired" in events and events[-1] != "released"
                events.append("collect")
                if state.block is not None:
                    state.block()
                if state.fail:
                    raise RuntimeError("query failed")
                if "SELECT *" in statement:
                    return [{"AGENT_RECOMMENDATION_ID": "rec-test"}]
                return []

            return SimpleNamespace(collect=collect)

    @contextmanager
    def lease(actual_settings, token, role, workload):
        assert actual_settings is settings
        assert token == "caller-token"
        assert role == state.role
        assert workload is deps.WarehouseWorkload.CONTROL
        events.append("acquired")
        try:
            yield SimpleNamespace(session=Session())
        finally:
            events.append("released")

    def unexpected_client(*args, **kwargs):
        raise AssertionError("Unexpected real or cached Snowflake connection")

    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    monkeypatch.setattr(auth, "extract_custom_oauth_context", extract_context)
    monkeypatch.setattr(auth, "resolve_and_upsert", resolve)
    monkeypatch.setattr(deps, "caller_write_lease", lease)
    for name in ("SnowflakeClient", "get_oauth_cached_client", "get_local_cached_client"):
        monkeypatch.setattr(deps, name, unexpected_client)
    application = FastAPI()
    application.dependency_overrides[deps.get_settings] = lambda: settings
    application.include_router(notifications.router)

    @application.get("/heartbeat")
    async def heartbeat():
        return {"alive": True}

    notifications.invalidate_read_cache("recommendations:")
    yield SimpleNamespace(app=application, events=events, statements=statements, state=state, settings=settings)
    notifications.invalidate_read_cache("recommendations:")


@pytest.mark.parametrize("method,path,body", _ROUTES)
def test_blocked_notification_query_does_not_block_unrelated_asgi_request(notification_app, method, path, body):
    entered = threading.Event()
    release = threading.Event()
    query_threads = []
    fixture = notification_app

    def block_query():
        query_threads.append(threading.get_ident())
        entered.set()
        # A bounded synchronous wait also releases the original broken handler,
        # so an event-loop stall produces an assertion failure, not a hung suite.
        if not release.wait(timeout=3):
            release.set()

    fixture.state.block = block_query

    async def exercise():
        loop_thread = threading.get_ident()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fixture.app), base_url="http://test",
        ) as client:
            blocked = asyncio.create_task(client.request(method, path, json=body))
            try:
                assert await asyncio.to_thread(entered.wait, 5), "Route never reached collect()"
                response = await asyncio.wait_for(client.get("/heartbeat"), timeout=1)
                assert response.status_code == 200
                assert response.json() == {"alive": True}
                assert not release.is_set(), "Heartbeat responded only after blocked SQL was released"
                assert not blocked.done()
                assert fixture.events[0:2] == ["authenticate", "acquired"]
                assert "released" not in fixture.events
                assert all(identity != loop_thread for identity in query_threads)
            finally:
                release.set()
                result = await asyncio.wait_for(blocked, timeout=5)
            assert result.status_code == 200, result.text
            assert fixture.events.count("authenticate") == 1
            assert fixture.events.count("acquired") == fixture.events.count("released") == 1
            assert fixture.events[-1] == "released"
            assert fixture.statements
            assert any("ALICE" in statement for statement in fixture.statements)
            assert all("SPOOFED" not in statement for statement in fixture.statements)

    asyncio.run(exercise())


@pytest.mark.parametrize("method,path,body", _ROUTES)
def test_notification_auth_denial_prevents_lease_and_query(notification_app, method, path, body):
    fixture = notification_app
    fixture.state.denied = True

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fixture.app), base_url="http://test",
        ) as client:
            response = await client.request(method, path, json=body)
        assert response.status_code == 401
        assert fixture.events == ["authenticate"]
        assert fixture.statements == []

    asyncio.run(exercise())


@pytest.mark.parametrize("method,path,body", _ROUTES[2:5])
def test_notification_query_failure_releases_dependency(notification_app, method, path, body):
    fixture = notification_app
    fixture.state.fail = True

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fixture.app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            response = await client.request(method, path, json=body)
        assert response.status_code == 500
        assert fixture.events == ["authenticate", "acquired", "collect", "released"]

    asyncio.run(exercise())


@pytest.mark.parametrize("method,path,body", _ROUTES[:2])
def test_notification_cache_remains_caller_role_scoped_and_auth_checked(notification_app, method, path, body):
    fixture = notification_app
    fixture.settings.backend_read_cache_v1 = True
    fixture.settings.backend_recommendation_cache_seconds = 60

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fixture.app), base_url="http://test",
        ) as client:
            first = await client.request(method, path, json=body)
            assert first.status_code == 200
            initial_queries = len(fixture.statements)
            assert initial_queries > 0
            cached = await client.request(method, path, json=body)
            assert cached.json() == first.json()
            assert len(fixture.statements) == initial_queries
            fixture.state.role = "OTHER_ROLE"
            assert (await client.request(method, path, json=body)).status_code == 200
            assert len(fixture.statements) > initial_queries
            role_queries = len(fixture.statements)
            fixture.state.user = "BOB"
            assert (await client.request(method, path, json=body)).status_code == 200
            assert len(fixture.statements) > role_queries
            fixture.state.user, fixture.state.role = "ALICE", "CALLER_ROLE"
            fixture.state.denied = True
            query_count = len(fixture.statements)
            denied = await client.request(method, path, json=body)
            assert denied.status_code == 401
            assert len(fixture.statements) == query_count
        assert fixture.events.count("authenticate") == 5
        assert fixture.events.count("acquired") == fixture.events.count("released") == 4

    asyncio.run(exercise())


@pytest.mark.parametrize("method,path,body", _ROUTES[3:5])
def test_notification_outcomes_still_invalidate_cached_reads(notification_app, method, path, body):
    fixture = notification_app
    fixture.settings.backend_read_cache_v1 = True
    fixture.settings.backend_recommendation_cache_seconds = 60

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fixture.app), base_url="http://test",
        ) as client:
            listing = "/recommendations?context_key=ctx-test"
            assert (await client.get(listing)).status_code == 200
            query_count = len(fixture.statements)
            assert (await client.get(listing)).status_code == 200
            assert len(fixture.statements) == query_count
            outcome = await client.request(method, path, json=body)
            assert outcome.status_code == 200
            assert outcome.json()["status"] == "recorded"
            query_count = len(fixture.statements)
            assert (await client.get(listing)).status_code == 200
            assert len(fixture.statements) > query_count
        assert fixture.events.count("acquired") == fixture.events.count("released") == 4

    asyncio.run(exercise())


@pytest.mark.parametrize("method,path,body", [
    pytest.param("POST", "/recommendations/evaluate", {
        "workspace_context": {"project_id": "project-test", "sttm_id": "mapping-test", "scope_type": "mapping"},
    }, id="evaluate"),
    pytest.param("GET", "/recommendations?project_id=project-test&sttm_id=mapping-test", None, id="list"),
    pytest.param("GET", "/notifications/pending?context_key=ctx-test&project_id=project-test&sttm_id=mapping-test", None, id="pending"),
])
def test_notification_inactive_scope_still_suppresses_retrieval(notification_app, method, path, body):
    fixture = notification_app

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fixture.app), base_url="http://test",
        ) as client:
            response = await client.request(method, path, json=body)
        assert response.status_code == 200
        assert response.json()["total"] == 0
        assert len(fixture.statements) == 1
        assert "RUNTIME_SUPPRESSED" in fixture.statements[0]
        assert "project-test" in fixture.statements[0]
        assert "mapping-test" in fixture.statements[0]
        assert fixture.events == ["authenticate", "acquired", "collect", "released"]

    asyncio.run(exercise())


def test_recommendation_title_comes_from_subject_not_question_code() -> None:
    items = _format_recommendations(
        [
            {
                "recommendation_id": "rec-1",
                "question_id": "Q6",
                "recommendation_type": "feedback_question",
                "recommendation_category": "relationship",
                "display_message": "Please confirm the relationship.",
                "agent_payload": {
                    "subject": "Contact family membership may create duplicate households",
                    "current_understanding": "Membership can fan out to multiple household rows.",
                },
                "content_version": 2,
            }
        ],
        {},
    )

    assert items[0]["title"] == "Contact family membership may create duplicate households"
    assert items[0]["question_id"] == "Q6"


def test_recommendation_dedupe_includes_content_version() -> None:
    base = {
        "recommendation_id": "rec-1",
        "group_key": "household-rule",
        "display_message": "Billing address selection uses the primary address.",
        "agent_payload": {},
    }
    items = _format_recommendations(
        [
            {**base, "content_version": 1, "confidence": 0.8},
            {**base, "content_version": 2, "confidence": 0.9},
        ],
        {},
    )

    assert [item["content_version"] for item in items] == [2, 1]
