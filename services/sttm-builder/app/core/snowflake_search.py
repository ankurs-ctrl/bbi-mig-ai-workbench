"""Cortex Search serving transport using the caller's existing Snowflake session."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import quote

from app.core.snowflake import SnowflakeClient
from app.core.snowflake_agent import _shared_http_client


class SearchUnavailableError(RuntimeError):
    def __init__(self, message: str, *, http_status: int | None = None,
                 error_code: str | None = None, request_id: str | None = None,
                 category: str | None = None, reason: str | None = None):
        super().__init__(message)
        self.http_status = http_status
        self.error_code = error_code
        self.request_id = request_id
        self.category = category
        self.reason = reason

    def diagnostics(self) -> dict[str, Any]:
        return {key: value for key, value in {
            "http_status": self.http_status, "error_code": self.error_code,
            "request_id": self.request_id, "category": self.category, "reason": self.reason,
        }.items() if value is not None}


def _safe_identifier(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) else None



def failure_category(http_status: int) -> str:
    if http_status == 404:
        return "endpoint_or_service_not_found"
    if http_status in {401, 403}:
        return "authentication_or_authorization"
    if http_status == 400:
        return "request_contract"
    if http_status == 429:
        return "rate_limited"
    return "upstream_failure"


def search_service(session: Any, service: str, *, query: str, columns: list[str],
                   filters: dict[str, Any], limit: int = 10,
                   diagnostic_host: str | None = None,
                   diagnostic_headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Never fall back to preview SQL or elevate to a service-account session."""
    parts = service.split(".")
    if len(parts) != 3 or any(not part for part in parts):
        raise ValueError("Search service must be database.schema.service")
    caller = getattr(session, "_workbench_search_context", None)
    if isinstance(caller, dict):
        if not caller.get("token") or not caller.get("host"):
            raise SearchUnavailableError("Caller OAuth Search context is incomplete")
        host = diagnostic_host or caller["host"]
        headers = {"Authorization": f"Bearer {caller['token']}",
                   "X-Snowflake-Authorization-Token-Type": "OAUTH", "Content-Type": "application/json"}
        if caller.get("role"):
            headers["X-Snowflake-Role"] = caller["role"]
    else:
        wrapper = SnowflakeClient.__new__(SnowflakeClient)
        wrapper._session = session
        context = wrapper.get_rest_session_context()
        host = diagnostic_host or context.host
        headers = {"Authorization": f'Snowflake Token="{context.token}"', "Content-Type": "application/json"}
    if not re.fullmatch(r"[A-Za-z0-9.-]+\.snowflakecomputing\.com", host):
        raise ValueError("Invalid Snowflake Search host")
    base_url = f"https://{host}"
    database, schema, name = (quote(part, safe="") for part in parts)
    url = f"{base_url}/api/v2/databases/{database}/schemas/{schema}/cortex-search-services/{name}:query"
    payload = {"query": query, "columns": columns, "filter": filters,
               "limit": max(1, min(limit, 1000))}
    client = _shared_http_client(base_url)
    for attempt in range(3):
        response = client.post(url, json=payload, timeout=30,
                               headers=diagnostic_headers or headers)
        if response.status_code in {429, 502, 503, 504} and attempt < 2:
            time.sleep(0.5 * (2 ** attempt))
            continue
        try:
            body = response.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        code = _safe_identifier(body.get("code"))
        message = str(body.get("message") or "").lower()
        reason = next((name for name, fragments in (
            ("service_not_found_or_not_authorized", ("does not exist", "not authorized", "not found")),
            ("unsupported_authentication", ("authentication", "token", "oauth")),
            ("service_unavailable", ("suspended", "unavailable", "not ready")),
            ("invalid_request", ("invalid", "unsupported", "malformed")),
        ) if any(fragment in message for fragment in fragments)), "unclassified") if code else None
        request_id = _safe_identifier(body.get("request_id") or body.get("requestId"))
        if response.status_code != 200:
            # Never retain response text, query context or authentication headers.
            raise SearchUnavailableError(f"Cortex Search returned HTTP {response.status_code}",
                                         http_status=response.status_code, error_code=code, request_id=request_id,
                                         category=failure_category(response.status_code), reason=reason)
        result = body.get("results")
        if not isinstance(result, list):
            raise SearchUnavailableError("Cortex Search returned an invalid result contract",
                                         http_status=response.status_code, error_code=code, request_id=request_id,
                                         reason=reason)
        return [item for item in result if isinstance(item, dict)]
    raise SearchUnavailableError("Cortex Search retry budget exhausted")