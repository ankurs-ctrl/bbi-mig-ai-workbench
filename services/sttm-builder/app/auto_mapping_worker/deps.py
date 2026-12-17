"""Isolated caller sessions for private Auto-map worker requests.

A worker invocation holds its session while model HTTP calls are in flight.
It must not borrow the single cached foreground session under request_scope:
that would serialize sibling batches and block the user's status polling.
"""
from collections.abc import Generator
from typing import Annotated
import time

from fastapi import Depends, Request

from app.api import deps as api_deps
from app.core.config import Settings, get_settings
from app.core.snowflake import SnowflakeClient, caller_write_lease
from app.core.warehouse_routing import WarehouseWorkload


def get_worker_session(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> Generator[SnowflakeClient, None, None]:
    token = api_deps._request_user_token(request, settings)
    role = api_deps._default_role_for_principal(request, settings)
    # Existing caller authentication and connection bounds still apply. A fresh
    # exclusive session cannot carry another batch's transactions/session state.
    started = time.perf_counter()
    with caller_write_lease(settings, token, role, WarehouseWorkload.AUTOMAP,
                            reusable=False) as client:
        request.state.automap_worker_session_ms = round((time.perf_counter() - started) * 1000, 2)
        yield client


def worker_control_session(
    client: Annotated[SnowflakeClient, Depends(get_worker_session)],
) -> SnowflakeClient:
    return client


def worker_agent_session(
    client: Annotated[SnowflakeClient, Depends(get_worker_session)],
) -> SnowflakeClient:
    return client


def install_worker_session_dependencies(app):
    # Both service dependencies share one request-scoped lease through FastAPI's
    # dependency cache. Overrides belong only to this private worker application.
    app.dependency_overrides[api_deps.get_snowflake_client] = worker_control_session
    app.dependency_overrides[api_deps.get_agent_snowflake_client] = worker_agent_session
