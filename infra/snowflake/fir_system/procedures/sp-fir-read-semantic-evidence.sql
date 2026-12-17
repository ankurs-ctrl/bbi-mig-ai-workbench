-- Reads rich semantic evidence for one exact table on demand. ReadPendingFIR
-- returns only a compact manifest so repeated records cannot exhaust the agent context.
DROP PROCEDURE IF EXISTS __STTM_METADATA_NAMESPACE__.SP_FIR_READ_SEMANTIC_EVIDENCE(VARCHAR, INTEGER);

CREATE OR REPLACE PROCEDURE __STTM_METADATA_NAMESPACE__.SP_FIR_READ_SEMANTIC_EVIDENCE(
    "TABLE_FQN" VARCHAR,
    "COLUMN_LIMIT" INTEGER DEFAULT 250,
    "FIR_RUN_ID" VARCHAR DEFAULT NULL
)
RETURNS VARIANT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.12'
PACKAGES = ('snowflake-snowpark-python')
HANDLER = 'read_semantic_evidence'
EXECUTE AS OWNER
AS
$$
import json


NS = "__STTM_METADATA_NAMESPACE__"
SEM_NS = "__SEMANTIC_REGISTRY_NAMESPACE__"
SEM_TABLE_OBJECT = "__SEMANTIC_TABLE_VIEWS_OBJECT__"
SEM_COLUMN_OBJECT = "__SEMANTIC_COLUMN_VIEWS_OBJECT__"
SEM_NATIVE_OBJECT = "__SEMANTIC_NATIVE_VIEWS_OBJECT__"


def _semantic_object(name):
    normalized = str(name or "").strip()
    return normalized if normalized.count(".") == 2 else f"{SEM_NS}.{normalized}"


def _rows(session, query, params=None):
    return [row.as_dict() for row in session.sql(query, params or []).collect()]


def read_semantic_evidence(session, table_fqn: str, column_limit: int = 250, fir_run_id: str = None) -> dict:
    normalized_fqn = str(table_fqn or "").strip().upper()
    if len(normalized_fqn.split(".")) != 3:
        return {
            "status": "invalid_request",
            "error": "TABLE_FQN must be a fully qualified DB.SCHEMA.TABLE name",
        }

    allowed = _rows(session, """
        SELECT e.SOURCE_TABLES, e.TARGET_TABLE, a.PROJECT_ID, a.PRECOMPUTE_ID, e.EVIDENCE_PAYLOAD
        FROM __STTM_METADATA_NAMESPACE__.VW_FIR_ACTIVE_EVIDENCE a
        JOIN __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f ON f.FIR_RECORD_ID=a.FIR_RECORD_ID
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e ON e.EVIDENCE_CONTEXT_ID=f.EVIDENCE_CONTEXT_ID
        WHERE a.RUN_ID=?
    """, [fir_run_id])
    pinned = []
    for row in allowed:
        if row.get('PRECOMPUTE_ID'):
            payload = row.get('EVIDENCE_PAYLOAD') or {}
            payload = json.loads(payload) if isinstance(payload, str) else payload
            pinned.extend(item for item in payload.get('semantic_context', [])
                          if str(item.get('fqn', '')).upper() == normalized_fqn)
    if any(row.get('PRECOMPUTE_ID') for row in allowed):
        if not pinned or not session.sql('SELECT RUN_ID FROM __STTM_METADATA_NAMESPACE__.VW_FIR_ACTIVE_EVIDENCE WHERE RUN_ID=? LIMIT 1', [fir_run_id]).collect():
            return {'status': 'rejected', 'error': 'Table outside pinned precompute scope or invocation expired.'}
        item = pinned[0]
        return dict(status='success', table_fqn=normalized_fqn, semantic_version_id=item['view_id'],
                    table_semantic=item['table_semantic_view'], column_semantics=item['column_semantics'],
                    curated_semantic_version=item.get('curated_semantics'), pinned=True)
    table_names = set()
    projects = set()
    for row in allowed:
        sources = row.get('SOURCE_TABLES') or []
        if isinstance(sources, str):
            sources = json.loads(sources)
        for entry in [*sources, row.get('TARGET_TABLE')]:
            if isinstance(entry, dict):
                entry = entry.get('qualified_name') or entry.get('fqn') or '.'.join(
                    str(entry.get(key) or '') for key in ('database','schema','table'))
            if entry:
                table_names.add(str(entry).upper())
                if str(entry).upper() == normalized_fqn and row.get('PROJECT_ID'):
                    projects.add(str(row['PROJECT_ID']))
    if normalized_fqn not in table_names or len(projects) != 1:
        return {"status":"rejected","error":"Table outside the active FIR evidence scope."}
    limit = max(1, min(int(column_limit or 250), 1000))
    table_source = _semantic_object(SEM_TABLE_OBJECT)
    column_source = _semantic_object(SEM_COLUMN_OBJECT)
    native_source = _semantic_object(SEM_NATIVE_OBJECT)

    table_rows = _rows(session, f"""
        SELECT * FROM {table_source}
        WHERE UPPER(COALESCE(FQN, CONCAT_WS('.', DATABASE_NAME, SCHEMA_NAME, TABLE_NAME))) = ?
        LIMIT 1
    """, [normalized_fqn])
    column_rows = _rows(session, f"""
        SELECT * FROM {column_source}
        WHERE UPPER(CONCAT_WS('.', DATABASE_NAME, SCHEMA_NAME, TABLE_NAME)) = ?
        LIMIT ?
    """, [normalized_fqn, limit])
    native_rows = _rows(session, f"""
        SELECT * FROM {native_source}
        WHERE UPPER(COALESCE(SOURCE_FQN, CONCAT_WS('.', DATABASE_NAME, SCHEMA_NAME, TABLE_NAME))) = ?
        LIMIT 1
    """, [normalized_fqn])
    curated_rows = _rows(session, f"""
        SELECT DISTINCT curated.*
        FROM {NS}.TBL_SEMANTIC_VIEW_VERSIONS curated,
             LATERAL FLATTEN(INPUT => curated.PROJECT_IDS) member
        WHERE UPPER(SEMANTIC_VIEW_FQN) = ?
          AND STATUS = 'active' AND VALIDATION_STATUS = 'validated'
          AND IS_ARRAY(PROJECT_IDS)
          AND member.VALUE::VARCHAR = ?
        ORDER BY VERSION_NUMBER DESC, UPDATED_AT DESC
        LIMIT 1
    """, [normalized_fqn, next(iter(projects))])

    if not session.sql('SELECT RUN_ID FROM __STTM_METADATA_NAMESPACE__.VW_FIR_ACTIVE_EVIDENCE WHERE RUN_ID=? LIMIT 1', [fir_run_id]).collect():
        return {'status': 'rejected', 'error': 'FIR invocation expired during read.'}
    return {
        "status": "success" if table_rows else "semantic_table_not_found",
        "table_fqn": normalized_fqn,
        "semantic_sources": {
            "table": table_source,
            "column": column_source,
            "native": native_source,
        },
        "table_semantic": table_rows[0] if table_rows else None,
        "column_semantics": column_rows,
        "column_rows_returned": len(column_rows),
        "column_limit": limit,
        "native_semantic_view": native_rows[0] if native_rows else None,
        "curated_semantic_version": curated_rows[0] if curated_rows else None,
    }
$$;
