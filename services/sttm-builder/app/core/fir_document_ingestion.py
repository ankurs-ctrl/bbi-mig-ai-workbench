"""Shared document persistence helpers for API and offline FIR ingestion."""

from __future__ import annotations

import hashlib
import json

from app.core.config import Settings, get_settings
from typing import Any

from app.core.excel_parser import ParsedExcelMapping
from app.core.sql_parser import ParsedSqlDocument


def merge_table_hints(detected: list[str], hints: str) -> list[str]:
    hint_values = split_table_values([hints])
    # Explicit physical selections are authoritative. Detected identifiers are
    # still retained in the parsed document as evidence.
    values = hint_values or split_table_values(detected)
    seen: set[str] = set()
    merged: list[str] = []
    for normalized in values:
        key = normalized.upper()
        if key in seen:
            continue
        seen.add(key)
        merged.append(normalized)
    return merged


def split_table_values(raw_values: list[str]) -> list[str]:
    values: list[str] = []
    for raw_value in raw_values:
        values.extend(
            part.strip()
            for part in str(raw_value or "")
            .replace("\r", "\n")
            .replace("\n", ",")
            .split(",")
        )
    normalized_values: list[str] = []
    for value in values:
        normalized = str(value or "").strip()
        key = normalized.upper()
        if not normalized or key in {"/", "SELF"}:
            continue
        normalized_values.append(normalized)
    return normalized_values


def upload_asset_id(content: bytes, project_id: str) -> str:
    """Identical documents are idempotent within, not across, project scopes."""
    project = str(project_id).strip()
    if not project:
        raise ValueError("An upload requires a project identity")
    identity = json.dumps([project, hashlib.sha256(content).hexdigest()], separators=(",", ":"))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]


def store_sql_asset(
    session: Any,
    asset_id: str,
    filename: str,
    sql_text: str,
    project_id: str,
    parsed: ParsedSqlDocument,
    workspace_context: dict[str, Any] | None = None,
    *,
    settings: Settings | None = None,
) -> None:
    """Store uploaded SQL as authoritative historical FIR evidence."""
    table = (settings or get_settings()).qualify_metadata_object_name("TBL_WORKBENCH_CLIENT_SQL_ASSETS")
    attributes_payload = parsed.to_dict()
    if workspace_context:
        attributes_payload["workspace_context"] = workspace_context
    attributes_payload["fir_evidence"] = {
        "evidence_class": "authored_historical_mapping",
        "authoritative_mapping": True,
        "base_confidence": 0.96,
        "provenance": "client_provided_sql",
        "meaning": (
            "A previously created mapping implementation. Treat its source/target mappings, "
            "CTE structure, joins, filters, transformations, and comments as authoritative "
            "historical evidence unless table resolution is ambiguous or stronger evidence "
            "explicitly contradicts it."
        ),
    }
    attributes = json.dumps(attributes_payload)
    session.sql(
        f"""
        MERGE INTO {table} target
        USING (SELECT ? AS SQL_ASSET_ID) source
        ON target.SQL_ASSET_ID = source.SQL_ASSET_ID
        WHEN NOT MATCHED THEN INSERT (
            SQL_ASSET_ID, TITLE, SQL_TEXT, SQL_KIND, DIALECT,
            DESCRIPTION, TAGS, ATTRIBUTES, PROJECT_ID,
            STATUS, CREATED_AT, UPDATED_AT
        ) VALUES (?, ?, ?, 'historical_mapping', 'snowflake',
                  ?, PARSE_JSON('[]'), PARSE_JSON(?), ?,
                  'active', CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
        """,
        [
            asset_id,
            asset_id,
            filename,
            sql_text,
            f"Uploaded SQL: {filename}",
            attributes,
            project_id,
        ],
    ).collect()


def store_excel_asset(
    session: Any,
    asset_id: str,
    filename: str,
    parsed: ParsedExcelMapping,
    project_id: str,
    *,
    settings: Settings | None = None,
) -> None:
    """Store an Excel or CSV mapping as authoritative historical FIR evidence."""
    table = (settings or get_settings()).qualify_metadata_object_name("TBL_WORKBENCH_CLIENT_SQL_ASSETS")
    attributes_payload = parsed.to_dict()
    is_csv = filename.lower().endswith(".csv")
    attributes_payload["fir_evidence"] = {
        "evidence_class": (
            "authored_csv_mapping_specification"
            if is_csv
            else "authored_mapping_workbook"
        ),
        "authoritative_mapping": True,
        "base_confidence": 0.97 if is_csv else 0.99,
        "provenance": (
            "client_provided_mapping_csv"
            if is_csv
            else "client_provided_mapping_workbook"
        ),
        "meaning": (
            "A previously created source-to-target mapping specification. Treat its column "
            "mappings, definitions, processing rules, dependencies, and ordering as "
            "authoritative historical evidence unless table resolution is ambiguous or "
            "stronger evidence explicitly contradicts it."
        ),
    }
    attributes = json.dumps(attributes_payload)
    session.sql(
        f"""
        MERGE INTO {table} target
        USING (SELECT ? AS SQL_ASSET_ID) source
        ON target.SQL_ASSET_ID = source.SQL_ASSET_ID
        WHEN NOT MATCHED THEN INSERT (
            SQL_ASSET_ID, TITLE, SQL_TEXT, SQL_KIND, DIALECT,
            DESCRIPTION, TAGS, ATTRIBUTES, PROJECT_ID,
            STATUS, CREATED_AT, UPDATED_AT
        ) VALUES (?, ?, ?, 'MAPPING', 'excel',
                  ?, PARSE_JSON('["excel_mapping"]'), PARSE_JSON(?), ?,
                  'active', CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
        """,
        [
            asset_id,
            asset_id,
            filename,
            json.dumps(parsed.to_dict()),
            f"Uploaded mapping: {filename}",
            attributes,
            project_id,
        ],
    ).collect()


def enqueue_resolved_document(
    session: Any, *, asset_id: str, project_id: str,
    references: list[tuple[str, str]], event_type: str, priority: bool,
    settings: Settings,
) -> dict[str, Any]:
    """Publish synchronous document evidence inside the caller's transaction.

    The admission lock makes retries reuse one immutable reference generation.
    SQL's asynchronous upload path already owns its receipt and does not call this.
    """
    import uuid
    from app.core.fir_asset_resolver import FIRAssetTableResolver

    version = 'fir-document-1'
    identity = hashlib.sha256(json.dumps(
        [version, project_id, asset_id, event_type, sorted(set(references))],
        separators=(',', ':'), sort_keys=True,
    ).encode()).hexdigest()
    table = settings.qualify_metadata_object_name('TBL_SQL_UPLOAD_REQUESTS')
    locked = session.sql(f"UPDATE {table} SET UPDATED_AT=CURRENT_TIMESTAMP() "
                         "WHERE REQUEST_ID='__admission_lock__'").collect()
    lock = locked[0].as_dict() if locked and hasattr(locked[0], 'as_dict') else dict(locked[0]) if locked else {}
    if lock.get('number of rows updated', lock.get('updated', 0)) != 1:
        raise RuntimeError('Document ingestion requires the upload admission lock')
    rows = session.sql(f"""SELECT REQUEST_ID,PROCESSING_ID FROM {table}
        WHERE PROJECT_ID=? AND CONTENT_IDENTITY=? AND PROCESSOR_VERSION=?
          AND REQUESTED_BY=CURRENT_USER() AND REQUESTED_ROLE=CURRENT_ROLE()
          AND STATUS='completed' AND REQUEST_PAYLOAD:reuse_request_id IS NULL""",
        [project_id, identity, version]).collect()
    if len(rows) > 1:
        raise RuntimeError('Conflicting document request identities')
    resolver = FIRAssetTableResolver(session, settings)
    if rows:
        request_id, generation = rows[0]['REQUEST_ID'], rows[0]['PROCESSING_ID']
        resolved = resolver.load_resolved(asset_id=asset_id, project_id=project_id,
                                          processing_generation=generation)
        expected = {(str(name).strip(), role) for name, role in references if str(name).strip()}
        actual = {(str(item.get('raw_identifier') or '').strip(), item.get('reference_role'))
                  for item in resolved}
        if not generation or actual != expected:
            raise RuntimeError('Stored document reference inventory is incomplete')
    else:
        request_id, generation = uuid.uuid4().hex, uuid.uuid4().hex
        resolved = resolver.resolve_and_store(asset_id=asset_id, project_id=project_id,
            references=references, processing_generation=generation)
        session.sql(f"""INSERT INTO {table}
            (REQUEST_ID,PROJECT_ID,REQUESTED_BY,REQUESTED_ROLE,CONTENT_IDENTITY,
             PROCESSOR_VERSION,PROCESSING_ID,REQUEST_PAYLOAD,RESULT_PAYLOAD,STATUS,STAGE,GENERATION)
            SELECT ?,?,CURRENT_USER(),CURRENT_ROLE(),?,?,?,PARSE_JSON(?),PARSE_JSON(?),
                   'completed','document_resolved',1""",
            [request_id, project_id, identity, version, generation,
             json.dumps({'producer': version, 'event_type': event_type}),
             json.dumps({'asset_id': asset_id})]).collect()
    enqueue_fir_document_event(session, asset_id, project_id, resolved,
        event_type=event_type, priority=priority, settings=settings,
        processing_generation=generation, upload_request_id=request_id)
    return {'references': resolved, 'upload_request_id': request_id,
            'processing_generation': generation}


def enqueue_fir_document_event(
    session: Any,
    asset_id: str,
    project_id: str,
    references: list[dict[str, Any]],
    *,
    event_type: str = "document.uploaded",
    priority: bool = False,
    workspace_context: dict[str, Any] | None = None,
    settings: Settings | None = None,
    processing_generation: str | None = None,
    upload_request_id: str | None = None,
) -> None:
    """Queue an uploaded document for the offline FIR pipeline."""
    table = (settings or get_settings()).qualify_metadata_object_name("TBL_WORKBENCH_FIR_EVENTS")
    unresolved = [
        item for item in references if item.get("resolution_status") != "resolved"
    ]
    payload = {
        "asset_id": asset_id,
        "project_id": project_id,
        "priority": priority,
        "table_references": references,
        "workspace_context": workspace_context or {},
        "inference_status": (
            "deferred_for_resolution" if unresolved else "ready_for_enrichment"
        ),
    }
    if bool(processing_generation) != bool(upload_request_id):
        raise ValueError('Upload evidence requires request identity and processing generation.')
    payload['sql_asset_id'] = asset_id
    if processing_generation:
        payload['upload_request_id'] = upload_request_id
        payload['processing_generation'] = processing_generation
        event_id = 'upload_' + hashlib.sha256(json.dumps([project_id, asset_id,
            processing_generation, event_type], separators=(',', ':')).encode()).hexdigest()[:40]
        session.sql(f"""MERGE INTO {table} target USING (SELECT ? EVENT_ID) source
            ON target.EVENT_ID=source.EVENT_ID
            WHEN MATCHED AND ? AND NOT COALESCE(target.EVENT_PAYLOAD:priority::BOOLEAN, FALSE)
            THEN UPDATE SET EVENT_PAYLOAD=OBJECT_INSERT(target.EVENT_PAYLOAD, 'priority', TRUE, TRUE)
            WHEN NOT MATCHED THEN INSERT (
              EVENT_ID,EVENT_TYPE,PAGE,SURFACE,ENTITY_TYPE,ENTITY_IDS,EVENT_PAYLOAD,MILESTONE)
            VALUES(source.EVENT_ID,?,'upload','DOCUMENT','sql_asset',PARSE_JSON(?),PARSE_JSON(?),'document_resolved')""",
            [event_id,priority,event_type,json.dumps([asset_id]),json.dumps(payload)]).collect()
    else:
        session.sql(
            f"""
            INSERT INTO {table} (
                EVENT_ID, EVENT_TYPE, PAGE, SURFACE, ENTITY_TYPE, ENTITY_IDS,
                EVENT_PAYLOAD, MILESTONE
            ) SELECT UUID_STRING(), ?, 'upload', 'DOCUMENT', 'sql_asset',
                     PARSE_JSON(?), PARSE_JSON(?), 'document_resolved'
            """, [event_type,json.dumps([asset_id]),json.dumps(payload)],
        ).collect()
