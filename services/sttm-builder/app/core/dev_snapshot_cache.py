from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from starlette.datastructures import Headers, QueryParams
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

_POST_READ_PATHS = {
    "/api/v1/table-selection/databases",
    "/api/v1/table-selection/schemas",
    "/api/v1/table-selection/tables",
    "/api/v1/table-selection/attributes",
    "/api/v1/table-selection/relationships",
    "/api/v1/table-selection/relationships/recommendations",
    "/api/v1/semantic-context/refresh",
}
_GET_PREFIXES = (
    "/api/v1/projects",
    "/api/v1/sttms/",
    "/api/v1/derived-sources",
    "/api/v1/semantic-context",
    "/api/v1/workbench/recommendations",
)
_DROP_BODY_KEYS = {"request_id", "trace_id", "warnings", "meta"}
# Successful writes under these paths change project/mapping reads (e.g. an
# autosave moves the mapping to the top of the "latest first" list).
_MUTATION_PREFIXES = ("/api/v1/projects", "/api/v1/sttms/", "/api/v1/upload/")
_MUTATION_STALE_PREFIXES = ("/api/v1/projects", "/api/v1/sttms/")


def _canonical_body(raw: bytes) -> bytes:
    if not raw:
        return b""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if isinstance(value, dict):
        value = {key: item for key, item in value.items() if key not in _DROP_BODY_KEYS}
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


class DevSnapshotCacheMiddleware:
    """Persist selected read-only API responses for credit-free local UI development.

    The cache is deliberately local-only and excludes SQL preview, agent, auth, upload,
    publish, autosave, and every other mutating endpoint.
    """

    def __init__(self, app: ASGIApp, *, mode: str, directory: str, ttl_seconds: int) -> None:
        self.app = app
        self.mode = mode.strip().lower()
        self.directory = Path(directory).expanduser().resolve()
        self.ttl_seconds = max(1, ttl_seconds)
        if self.mode not in {"off", "auto", "record", "replay"}:
            raise ValueError("DEV_SNAPSHOT_CACHE_MODE must be off, auto, record, or replay")
        if self.mode != "off":
            self.directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _eligible(method: str, path: str) -> bool:
        if method == "POST":
            return path in _POST_READ_PATHS
        return method == "GET" and path.startswith(_GET_PREFIXES)

    def _purge_stale_reads(self) -> None:
        for cache_file in self.directory.glob("*.json"):
            try:
                cached_path = str(json.loads(cache_file.read_text(encoding="utf-8")).get("path", ""))
                if cached_path.startswith(_MUTATION_STALE_PREFIXES):
                    cache_file.unlink(missing_ok=True)
            except (OSError, TypeError, ValueError, AttributeError):
                logger.warning("Ignoring invalid dev snapshot %s", cache_file, exc_info=True)

    async def _forward_mutation(self, scope: Scope, receive: Receive, send: Send) -> None:
        status = 500

        async def status_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message.get("status", 500))
            await send(message)

        await self.app(scope, receive, status_send)
        if status < 400:
            self._purge_stale_reads()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.mode == "off":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        if not self._eligible(method, path):
            # Replay mode keeps its fixtures: purging would make reads fail offline.
            if self.mode != "replay" and method != "GET" and path.startswith(_MUTATION_PREFIXES):
                await self._forward_mutation(scope, receive, send)
            else:
                await self.app(scope, receive, send)
            return

        force_refresh = QueryParams(scope.get("query_string", b"")).get("force_refresh", "").lower()
        if force_refresh in {"1", "true", "yes", "on"}:
            if self.mode == "replay":
                # Replay-only development must not unexpectedly access Snowflake.
                body = json.dumps({"detail": "Fresh data is unavailable in development replay-only mode."}).encode()
                await send({"type": "http.response.start", "status": 503, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": body})
            else:
                # Bypass both reading and recording: a force-refresh URL is not
                # an immutable fixture and may be reopened after another save.
                await self.app(scope, receive, send)
            return

        messages: list[Message] = []
        raw_body = b""
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] == "http.request":
                raw_body += message.get("body", b"")
                if not message.get("more_body", False):
                    break

        headers = Headers(scope=scope)
        identity = "|".join(
            filter(
                None,
                (
                    headers.get("sf-context-current-user-email"),
                    headers.get("x-workbench-oauth-email"),
                    headers.get("x-workbench-oauth-role"),
                ),
            )
        ).lower()
        material = b"\n".join(
            (method.encode(), path.encode(), scope.get("query_string", b""), identity.encode(), _canonical_body(raw_body))
        )
        digest = hashlib.sha256(material).hexdigest()
        cache_file = self.directory / f"{digest}.json"

        if self.mode in {"auto", "replay"} and cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if time.time() - float(cached["created_at"]) <= self.ttl_seconds:
                    response_headers = [
                        (str(k).encode("latin-1"), str(v).encode("latin-1"))
                        for k, v in cached["headers"]
                        if str(k).lower() not in {"content-length", "transfer-encoding"}
                    ]
                    response_headers.append((b"x-workbench-dev-snapshot", b"hit"))
                    body = str(cached["body"]).encode("utf-8")
                    response_headers.append((b"content-length", str(len(body)).encode()))
                    await send({"type": "http.response.start", "status": int(cached["status"]), "headers": response_headers})
                    await send({"type": "http.response.body", "body": body})
                    return
            except (OSError, KeyError, TypeError, ValueError):
                logger.warning("Ignoring invalid dev snapshot %s", cache_file, exc_info=True)
        if self.mode == "replay":
            body = json.dumps({"detail": "No development snapshot exists for this read request."}).encode()
            await send({"type": "http.response.start", "status": 503, "headers": [(b"content-type", b"application/json"), (b"x-workbench-dev-snapshot", b"miss")]})
            await send({"type": "http.response.body", "body": body})
            return

        replay_index = 0
        async def replay_receive() -> Message:
            nonlocal replay_index
            if replay_index < len(messages):
                item = messages[replay_index]
                replay_index += 1
                return item
            return {"type": "http.disconnect"}

        response_start: Message | None = None
        response_body = bytearray()
        async def capture_send(message: Message) -> None:
            nonlocal response_start
            if message["type"] == "http.response.start":
                response_start = message
            elif message["type"] == "http.response.body":
                response_body.extend(message.get("body", b""))
            await send(message)

        await self.app(scope, replay_receive, capture_send)
        if response_start and int(response_start.get("status", 500)) == 200:
            content_type = Headers(raw=response_start.get("headers", [])).get("content-type", "")
            if "application/json" in content_type:
                payload: dict[str, Any] = {
                    "version": 1,
                    "created_at": time.time(),
                    "method": method,
                    "path": path,
                    "status": 200,
                    "headers": [
                        [key.decode("latin-1"), value.decode("latin-1")]
                        for key, value in response_start.get("headers", [])
                        if key.decode("latin-1").lower() in {"content-type", "cache-control"}
                    ],
                    "body": response_body.decode("utf-8"),
                }
                temporary = cache_file.with_suffix(f".{os.getpid()}.tmp")
                temporary.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
                temporary.replace(cache_file)
