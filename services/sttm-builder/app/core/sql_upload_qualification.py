"""Bounded, synchronous qualification of table names found in uploaded SQL.

Uploaded SQL frequently uses one- or two-part names. The upload response must
return DATABASE.SCHEMA.TABLE identities quickly so the workspace can be built
and persisted without dropping sources. Resolution precedence:

1. Caller-bound DESCRIBE of deduplicated fully qualified SQL identities.
2. Exact candidates from workspace hints and USE context.
3. Project identities, then bounded discovery in relevant databases only.

All phases share a request-local five-second/eight-call budget with inspection.
Ambiguous names are reported with candidates; nothing is guessed.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Iterable

from app.core.config import Settings
from app.core.upload_reference_status import (
    UploadLookupContext, _MAX_UNIQUE_REFERENCES, _failure_reason,
    identifier_parts, qualified_identifier,
)

logger = logging.getLogger(__name__)

_MAX_LOOKUP_DATABASES = 4


def _parts(identifier: str) -> list[str]:
    return list(identifier_parts(identifier))


def _row(database: str, schema: str, table: str, method: str) -> dict[str, Any]:
    return {
        "DATABASE_NAME": database,
        "SCHEMA_NAME": schema,
        "TABLE_NAME": table,
        "FQN": qualified_identifier((database, schema, table)),
        "SEMANTIC_AVAILABLE": False,
        "SOURCE_METHOD": method,
    }


def _quoted_database(database: str) -> str:
    return '"' + database.replace('"', '""') + '"'


class SqlUploadQualifier:
    def __init__(
        self, session: Any, settings: Settings, *, lookup_context: UploadLookupContext | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self.lookup_context = lookup_context if lookup_context is not None else UploadLookupContext(session)
        self.lookup_context.require_session(session)
        self.metadata_warnings: list[dict[str, Any]] = []

    def warn(self, scope: str, reason: str) -> None:
        self.metadata_warnings.append({
            "code": "UPLOAD_QUALIFICATION_UNKNOWN", "scope": scope,
            "reason": reason, "status": "unknown",
            "message": "Table qualification checks are incomplete; unresolved identifiers are unknown, not confirmed missing.",
        })

    def _collect(self, query: str, params: list[Any], timeout_seconds: int) -> list[Any]:
        rows, reason = self.lookup_context.collect(query, params, timeout_seconds=timeout_seconds)
        if rows is None:
            raise RuntimeError(reason)
        return rows

    def project_defaults(self, project_id: str, timeout_seconds: int = 5) -> dict[str, str]:
        table = self._settings.qualify_metadata_object_name("TBL_PROJECTS")
        try:
            rows = self._collect(
                f"SELECT PROJECT_METADATA FROM {table} WHERE PROJECT_ID = ?",
                [project_id],
                timeout_seconds,
            )
        except Exception as exc:
            self.warn("project_defaults", _failure_reason(exc))
            return {}
        metadata: Any = rows[0]["PROJECT_METADATA"] if rows else {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except ValueError:
                metadata = {}
        metadata = metadata if isinstance(metadata, dict) else {}

        def pick(*keys: str) -> str:
            for key in keys:
                value = str(metadata.get(key) or "").strip()
                if value:
                    parts = identifier_parts(value)
                    return parts[0] if len(parts) == 1 else ""
            return ""

        return {
            "source_database": pick("source_database", "database", "database_name"),
            "source_schema": pick("source_schema", "schema", "schema_name"),
            "target_database": pick("target_database", "database", "database_name"),
            "target_schema": pick("target_schema", "schema", "schema_name"),
        }

    def project_known_tables(
        self, project_id: str, table_names: list[str], timeout_seconds: int = 5
    ) -> list[dict[str, Any]]:
        if not table_names:
            return []
        sources = self._settings.qualify_metadata_object_name(
            self._settings.snowflake_sttm_sources_table
        )
        sttms = self._settings.qualify_metadata_object_name(
            self._settings.snowflake_sttm_table
        )
        placeholders = ", ".join("?" for _ in table_names)
        try:
            rows = self._collect(
                f"""
                SELECT DISTINCT s.DATABASE_NAME, s.SCHEMA_NAME, s.TABLE_NAME
                FROM {sources} s
                JOIN {sttms} m ON TO_VARCHAR(m.STTM_ID) = TO_VARCHAR(s.STTM_ID)
                WHERE TO_VARCHAR(m.PROJECT_ID) = ?
                  AND NULLIF(s.DATABASE_NAME, '') IS NOT NULL
                  AND NULLIF(s.SCHEMA_NAME, '') IS NOT NULL
                  AND s.TABLE_NAME IN ({placeholders})
                """,
                [project_id, *table_names],
                timeout_seconds,
            )
        except Exception as exc:
            self.warn("project_tables", _failure_reason(exc))
            logger.debug("Project table lookup unavailable for %s", project_id, exc_info=True)
            return []
        return [
            _row(
                str(row["DATABASE_NAME"]),
                str(row["SCHEMA_NAME"]),
                str(row["TABLE_NAME"]),
                "project_known_table",
            )
            for row in rows
        ]

    def information_schema_tables(
        self,
        databases: Iterable[str],
        table_names: list[str],
        *,
        deadline: float,
        timeout_seconds: int,
    ) -> list[dict[str, Any]]:
        if not table_names:
            return []
        placeholders = ", ".join("?" for _ in table_names)
        rows_out: list[dict[str, Any]] = []
        candidates = list(dict.fromkeys(db for db in databases if db))
        if len(candidates) > _MAX_LOOKUP_DATABASES:
            self.warn("catalog", "database_limit")
        for database in candidates[:_MAX_LOOKUP_DATABASES]:
            remaining = int(deadline - time.monotonic())
            if remaining < 1:
                self.warn("catalog", "deadline_exhausted")
                break
            try:
                rows = self._collect(
                    f"""
                    SELECT TABLE_CATALOG, TABLE_SCHEMA, TABLE_NAME
                    FROM IDENTIFIER(?)
                    WHERE TABLE_SCHEMA <> 'INFORMATION_SCHEMA'
                      AND TABLE_NAME IN ({placeholders})
                    """,
                    [f"{_quoted_database(database)}.INFORMATION_SCHEMA.TABLES", *table_names],
                    min(timeout_seconds, remaining),
                )
            except Exception as exc:
                self.warn("catalog", _failure_reason(exc))
                logger.debug("INFORMATION_SCHEMA lookup failed for %s", database, exc_info=True)
                continue
            rows_out.extend(
                _row(
                    str(row["TABLE_CATALOG"]),
                    str(row["TABLE_SCHEMA"]),
                    str(row["TABLE_NAME"]),
                    "sync_scoped_catalog",
                )
                for row in rows
            )
        return rows_out

    def current_database(self, timeout_seconds: int = 3) -> str:
        try:
            rows = self._collect("SELECT CURRENT_DATABASE() AS DB", [], timeout_seconds)
            return str(rows[0]["DB"] or "") if rows else ""
        except Exception as exc:
            self.warn("current_database", _failure_reason(exc))
            return ""


def resolve_reference(
    identifier: str,
    catalog: list[dict[str, Any]],
    *,
    preferred: list[tuple[str, str]],
) -> dict[str, Any]:
    """Resolve one identifier, breaking ties with preferred database/schema."""
    parts = _parts(identifier)
    if len(parts) == 3:
        return {
            "resolution_status": "resolved",
            "resolved_fqn": qualified_identifier(tuple(parts)),
            "candidate_fqns": [qualified_identifier(tuple(parts))],
            "resolution_method": "exact_fqn",
            "resolution_confidence": 1.0,
        }
    if not parts:
        return {
            "resolution_status": "unresolved",
            "resolved_fqn": None,
            "candidate_fqns": [],
            "resolution_method": "unresolved",
            "resolution_confidence": 0.0,
        }
    if len(parts) == 2:
        candidates = [
            row for row in catalog
            if row["SCHEMA_NAME"] == parts[0] and row["TABLE_NAME"] == parts[1]
        ]
    else:
        candidates = [row for row in catalog if row["TABLE_NAME"] == parts[0]]
    unique = {row["FQN"]: row for row in candidates}
    candidates = list(unique.values())
    if len(candidates) > 1:
        for database, schema in preferred:
            if not database:
                continue
            narrowed = [
                row for row in candidates
                if row["DATABASE_NAME"] == database
                and (len(parts) == 2 or not schema or row["SCHEMA_NAME"] == schema)
            ]
            if len(narrowed) == 1:
                candidates = narrowed
                break
    if len(candidates) == 1:
        selected = candidates[0]
        return {
            "resolution_status": "resolved",
            "resolved_fqn": selected["FQN"],
            "candidate_fqns": [selected["FQN"]],
            "resolution_method": str(selected.get("SOURCE_METHOD") or "sync_scoped_catalog"),
            "resolution_confidence": 0.95
            if selected.get("SOURCE_METHOD") in {"workspace_table", "project_known_table"}
            else 0.9,
        }
    return {
        "resolution_status": "ambiguous" if candidates else "unresolved",
        "resolved_fqn": None,
        "candidate_fqns": sorted(row["FQN"] for row in candidates),
        "resolution_method": "sync_scoped_catalog",
        "resolution_confidence": 0.0,
    }


def qualify_upload_references(
    session: Any,
    settings: Settings,
    *,
    project_id: str,
    references: list[tuple[str, str]],
    use_context: dict[str, str | None] | None = None,
    known_tables: list[str] | None = None,
    budget_seconds: float = 8.0,
    lookup_context: UploadLookupContext | None = None,
) -> list[dict[str, Any]]:
    """Return upload table references with synchronous qualification applied."""
    context = lookup_context if lookup_context is not None else UploadLookupContext(session)
    context.require_session(session)
    context.deadline = min(context.deadline, time.monotonic() + budget_seconds)
    deadline = context.deadline
    qualifier = SqlUploadQualifier(session, settings, lookup_context=context)
    exact = list(dict.fromkeys(
        parts for identifier, _role in references
        for parts in [identifier_parts(identifier)] if len(parts) == 3
    ))
    partial_count = len({identifier_parts(identifier) for identifier, _role in references
                         if 0 < len(identifier_parts(identifier)) < 3})
    for index, parts in enumerate(exact[:_MAX_UNIQUE_REFERENCES]):
        context.describe(parts, reserve_calls=len(exact) - index - 1 + partial_count)

    use_context = use_context or {}
    # Parser USE context already contains decoded identifier components.
    use_database = str(use_context.get("database") or "")
    use_schema = str(use_context.get("schema") or "")

    known_rows: list[dict[str, Any]] = []
    for value in known_tables or []:
        parts = _parts(value)
        if len(parts) == 3:
            known_rows.append(_row(*parts, method="workspace_table"))
    document_databases = [
        parts[0]
        for identifier, _role in references
        for parts in [_parts(identifier)]
        if len(parts) == 3
    ]

    defaults: dict[str, str] = {}
    catalog: list[dict[str, Any]] = list(known_rows)
    partials = list(dict.fromkeys(
        identifier for identifier, _role in references if 0 < len(_parts(identifier)) < 3
    ))
    if len(partials) > _MAX_UNIQUE_REFERENCES:
        qualifier.warn("catalog", "reference_limit")
    partials = partials[:_MAX_UNIQUE_REFERENCES]

    def unresolved() -> list[str]:
        return [identifier for identifier in partials if resolve_reference(
            identifier, catalog, preferred=[(use_database, use_schema)],
        )["resolution_status"] == "unresolved"]

    # Workspace identities and USE candidates are tried before any project or
    # catalog discovery. A hint alone is not evidence of caller accessibility.
    for index, identifier in enumerate(partials):
        resolution = resolve_reference(identifier, catalog, preferred=[(use_database, use_schema)])
        parts = _parts(identifier)
        candidate = resolution.get("resolved_fqn")
        if resolution["resolution_status"] == "unresolved" and use_database and (len(parts) == 2 or use_schema):
            candidate = qualified_identifier((use_database, *(parts if len(parts) == 2 else [use_schema, *parts])))
        if candidate:
            candidate_parts = identifier_parts(candidate)
            reason = context.describe(candidate_parts, reserve_calls=len(partials) - index - 1)
            if reason is None and resolution["resolution_status"] != "resolved":
                catalog.append(_row(*candidate_parts, method="use_context"))
            elif reason:
                qualifier.warn("exact_candidate", reason)

    pending = unresolved()
    if pending:
        defaults = qualifier.project_defaults(project_id)
        catalog.extend(qualifier.project_known_tables(project_id, sorted({_parts(name)[-1] for name in pending})))
        # Project-known identities also precede broader database discovery.
        for identifier in pending:
            resolution = resolve_reference(identifier, catalog, preferred=[
                (use_database, use_schema),
                (defaults.get("source_database", ""), defaults.get("source_schema", "")),
                (defaults.get("target_database", ""), defaults.get("target_schema", "")),
            ])
            if resolution.get("resolved_fqn"):
                context.describe(identifier_parts(resolution["resolved_fqn"]))
        still_missing = sorted({_parts(name)[-1] for name in unresolved()})
        if still_missing and time.monotonic() < deadline:
            databases = [
                use_database,
                defaults.get("source_database", ""),
                defaults.get("target_database", ""),
                *document_databases,
                *(row["DATABASE_NAME"] for row in known_rows),
            ]
            if not any(databases):
                databases.append(qualifier.current_database())
            discovered = qualifier.information_schema_tables(
                databases, still_missing, deadline=deadline, timeout_seconds=5,
            )
            catalog.extend(discovered)
            for row in discovered:
                parts = identifier_parts(row["FQN"])
                if len(context.catalog) < _MAX_UNIQUE_REFERENCES or parts in context.catalog:
                    context.catalog[parts] = None
        elif still_missing:
            qualifier.warn("catalog", "deadline_exhausted")

    items: list[dict[str, Any]] = []
    for index, (identifier, role) in enumerate(references):
        normalized = str(identifier or "").strip()
        if not normalized:
            continue
        role_prefix = "target" if role == "target" else "source"
        preferred = [
            (use_database, use_schema),
            (
                defaults.get(f"{role_prefix}_database", ""),
                defaults.get(f"{role_prefix}_schema", ""),
            ),
            *((database, "") for database in document_databases),
        ]
        resolution = resolve_reference(normalized, catalog, preferred=preferred)
        diagnostics: dict[str, Any] = {}
        if 0 < len(_parts(normalized)) < 3 and normalized not in partials:
            resolution.update(resolution_status="lookup_failed", resolved_fqn=None,
                              candidate_fqns=[], resolution_confidence=0.0)
        if len(_parts(normalized)) < 3 and qualifier.metadata_warnings:
            diagnostics["metadata_warnings"] = list(qualifier.metadata_warnings)
            if resolution["resolution_status"] in {"unresolved", "lookup_failed"}:
                resolution["resolution_status"] = "lookup_failed"
                diagnostics.update(
                    catalog_status="lookup_failed", semantic_status="lookup_failed",
                    resolution_error="Table qualification is unknown; the identifier has not been proven missing.",
                )
        items.append(
            {
                "reference_id": f"sync:{index}:{role}",
                "raw_identifier": normalized,
                "reference_role": role,
                "semantic_table_view_id": None,
                "semantic_status": "pending",
                **resolution,
                **diagnostics,
            }
        )
    return items


__all__ = [
    "SqlUploadQualifier",
    "qualify_upload_references",
    "resolve_reference",
]
