"""Compatibility wrapper for Snowflake text completion functions."""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

from app.agent_runs.service_connections import sql_diagnostics

logger = logging.getLogger(__name__)


class StructuredCompletionError(RuntimeError):
    """Safe failure metadata; provider text and prompts are never exposed."""

    def __init__(self, category: str, diagnostics: dict[str, str] | None = None):
        super().__init__(category)
        self.diagnostics = dict(diagnostics or {})


def completion_stopped(error: BaseException) -> bool:
    """Execution/authentication controls must not turn into optional-model fallback."""
    return getattr(error, "error_code", None) in {
        "budget_exhausted", "execution_cancelled", "worker_lease_lost",
        "authentication_required", "delegated_credentials_rotated",
    } or sql_diagnostics(error).get("native_code") == "390114"


def _check_schema(schema: Any, depth: int = 0) -> None:
    # These host-authored schemas deliberately use a small, closed JSON Schema
    # subset. Reject unknown keywords rather than silently skipping validation.
    if not isinstance(schema, dict) or depth > 20 or set(schema) - {
        "type", "properties", "required", "items", "enum", "additionalProperties", "description",
    }:
        raise ValueError("unsupported_schema")
    kind = schema.get("type")
    if kind not in {"object", "array", "string", "number", "integer", "boolean", "null"}:
        raise ValueError("invalid_schema_type")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ValueError("invalid_schema_enum")
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if (not isinstance(properties, dict) or not isinstance(required, list)
                or any(not isinstance(key, str) or key not in properties for key in required)
                or not isinstance(schema.get("additionalProperties", True), bool)):
            raise ValueError("invalid_object_schema")
        for key, child in properties.items():
            if not isinstance(key, str):
                raise ValueError("invalid_property_name")
            _check_schema(child, depth + 1)
    elif kind == "array":
        _check_schema(schema.get("items"), depth + 1)


def _validate_json(value: Any, schema: dict[str, Any]) -> None:
    kind = schema["type"]
    valid = {
        "object": isinstance(value, dict), "array": isinstance(value, list),
        "string": isinstance(value, str), "boolean": type(value) is bool,
        "null": value is None,
        "number": type(value) in (int, float), "integer": type(value) is int,
    }[kind]
    if not valid or ("enum" in schema and value not in schema["enum"]):
        raise ValueError("invalid_response_type_or_enum")
    if kind == "object":
        properties = schema.get("properties", {})
        if any(key not in value for key in schema.get("required", [])):
            raise ValueError("missing_response_field")
        if schema.get("additionalProperties") is False and set(value) - set(properties):
            raise ValueError("unexpected_response_field")
        for key, child in properties.items():
            if key in value:
                _validate_json(value[key], child)
    elif kind == "array":
        for item in value:
            _validate_json(item, schema["items"])


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("nonfinite_json_number")


def _structured_rows(query: Any, timeout: int, check_active: Callable[[], None] | None) -> list[Any]:
    params = {"STATEMENT_TIMEOUT_IN_SECONDS": str(timeout)}
    if check_active is None:
        return query.collect(statement_params=params)
    # Cancel only this query, never all work on the caller's shared session.
    deadline = time.monotonic() + timeout
    job = query.collect(block=False, statement_params=params)
    try:
        while True:
            check_active()
            if time.monotonic() >= deadline:
                raise TimeoutError("structured_completion_timeout")
            if job.is_done():
                return job.result()
            time.sleep(0.1)
    except BaseException:
        try:
            job.cancel()
        except Exception:
            logger.warning("Structured completion query cancellation could not be confirmed")
        raise


def complete_structured(
    session: Any, *, model: str, prompt: str, response_format: dict[str, Any],
    timeout_seconds: int = 60, before_call: Callable[[], None] | None = None,
    check_active: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """One bounded call on the supplied caller session, without transport fallback.

    Type model/prompt qmark expressions explicitly and make the validated host
    schema a constant expression. The connector already binds strings as TEXT;
    whether server overload/constant resolution caused 2139 remains unproven
    without same-app/RSS verification. Never interpolate prompt text,
    switch roles, acquire service credentials, or retry a failed provider call.
    """
    started = time.perf_counter()
    status, diagnostics = "failed", {}
    try:
        model = model.strip() if isinstance(model, str) else ""
        if not model or not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("invalid_completion_input")
        timeout = int(timeout_seconds)
        if not 0 < timeout <= 1800:
            raise ValueError("invalid_completion_timeout")
        if (not isinstance(response_format, dict) or set(response_format) != {"type", "schema"}
                or response_format.get("type") != "json"):
            raise ValueError("invalid_response_format")
        schema = response_format["schema"]
        _check_schema(schema)
        if schema["type"] != "object":
            raise ValueError("response_must_be_object")
        encoded = json.dumps(response_format, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        if len(encoded) > 65536 or len(prompt.encode("utf-8")) > 1_000_000:
            raise ValueError("completion_input_too_large")
        # Escape both Snowflake string-literal escape characters, after JSON
        # serialization. The model and prompt remain bound, never SQL text.
        literal = encoded.replace("\\", "\\\\").replace("'", "''")
        if check_active:
            check_active()
        if before_call:
            before_call()
        if check_active:
            check_active()
        query = session.sql(
            "SELECT AI_COMPLETE(model => CAST(? AS VARCHAR), prompt => CAST(? AS VARCHAR), "
            f"response_format => PARSE_JSON('{literal}')) AS RESPONSE",
            params=[model, prompt],
        )
        rows = _structured_rows(query, timeout, check_active)
        if check_active:
            check_active()
        raw = _response_value(rows)
        # Round-trip native objects too: reject non-JSON objects and NaN/Infinity.
        text = raw if isinstance(raw, str) else json.dumps(raw, allow_nan=False)
        if len(text.encode("utf-8")) > 1_000_000:
            raise ValueError("completion_output_too_large")
        value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        _validate_json(value, schema)
        # Python's JSON decoder accepts overflowing exponents (1e999).
        json.dumps(value, allow_nan=False)
        status = "succeeded"
        return value
    except Exception as exc:
        diagnostics = sql_diagnostics(exc)
        if completion_stopped(exc):
            status = "stopped"
            raise
        category = "structured_completion_timeout" if isinstance(exc, TimeoutError) else "structured_completion_failed"
        raise StructuredCompletionError(category, diagnostics) from None
    finally:
        log = logger.info if status == "succeeded" else logger.warning
        log("Structured completion status=%s latency_ms=%s diagnostics=%s", status,
            round((time.perf_counter() - started) * 1000), diagnostics)


class CortexCompletionUnavailable(RuntimeError):
    """Raised when neither supported Snowflake completion function is callable."""


def _is_unknown_function(exc: Exception) -> bool:
    message = str(exc).lower()
    return (
        "unknown user-defined function" in message
        or "unknown function" in message
        or "does not exist or not authorized" in message
    )


def _response_value(rows: list[Any]) -> Any:
    if not rows:
        return None
    row = rows[0]
    if hasattr(row, "as_dict"):
        data = row.as_dict(recursive=True)
        return data.get("RESPONSE") or data.get("response")
    if isinstance(row, dict):
        return row.get("RESPONSE") or row.get("response")
    return row[0]


def _collect(query: Any, timeout_seconds: int | None) -> list[Any]:
    if timeout_seconds:
        return query.collect(
            statement_params={"STATEMENT_TIMEOUT_IN_SECONDS": timeout_seconds}
        )
    return query.collect()


def complete_text(
    session: Any,
    *,
    model: str,
    prompt: str,
    timeout_seconds: int | None = None,
) -> Any:
    """Call current AI_COMPLETE, falling back to legacy Cortex COMPLETE.

    AI_COMPLETE is Snowflake's current interface. The legacy function remains a
    compatibility path for accounts where the newer alias has not been enabled.
    Non-function errors (for example an invalid model) are preserved instead of
    being hidden behind a second call.
    """

    try:
        query = session.sql(
            "SELECT AI_COMPLETE(?, ?) AS RESPONSE",
            params=[model, prompt],
        )
        rows = _collect(query, timeout_seconds)
        response = _response_value(rows)
        if response is not None:
            return response
    except Exception as current_exc:
        if not _is_unknown_function(current_exc):
            raise CortexCompletionUnavailable(str(current_exc)) from current_exc

    try:
        query = session.sql(
            "SELECT SNOWFLAKE.CORTEX.COMPLETE(?, ?) AS RESPONSE",
            params=[model, prompt],
        )
        rows = _collect(query, timeout_seconds)
        return _response_value(rows)
    except Exception as legacy_exc:
        raise CortexCompletionUnavailable(
            "Snowflake AI completion is unavailable for the active caller role. "
            "Grant SNOWFLAKE.AI_FUNCTIONS_USER and confirm regional/model availability."
        ) from legacy_exc
