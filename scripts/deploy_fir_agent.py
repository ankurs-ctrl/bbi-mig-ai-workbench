#!/usr/bin/env python3
"""Deploy AGT_FIR_SYSTEM Cortex Agent and its supporting procedures to Snowflake.

Reads credentials from services/sttm-builder/.env.local.
Deploys: SP_FIR_READ_DOCUMENTS, SP_FIR_READ_PENDING_RECORDS, SP_FIR_STORE_INFERENCE,
         SP_FIR_STORE_RECOMMENDATION, SP_FIR_RUN_AGENT_NATIVE, and AGT_FIR_SYSTEM.
"""
from __future__ import annotations

import argparse
import sys
from io import StringIO
from pathlib import Path

import snowflake.connector


SOURCE_NAMESPACE = "FFP_HDP_CRM_MIG_DB_DEV.SCH_STTM_METADATA"
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in env_path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def render_sql(raw_sql: str, namespace: str, warehouse: str, env: dict[str, str] | None = None) -> str:
    env = env or {}
    semantic_namespace = ".".join((env.get("SNOWFLAKE_SEMANTIC_VIEWS_DATABASE", namespace.split(".")[0]), env.get("SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA", namespace.split(".")[1])))
    return (
        raw_sql
        .replace("__STTM_METADATA_NAMESPACE__", namespace)
        .replace("__WAREHOUSE_NAME__", warehouse)
        .replace("__SERVICE_OWNER_ROLE__", env.get('SNOWFLAKE_ROLE', '__SERVICE_OWNER_ROLE__'))
        .replace("__SEMANTIC_REGISTRY_NAMESPACE__", semantic_namespace)
        .replace("__SEMANTIC_TABLE_VIEWS_OBJECT__", env.get("SNOWFLAKE_SEMANTIC_TABLE_VIEWS_TABLE", "LATEST_TABLE_VIEWS"))
        .replace("__SEMANTIC_COLUMN_VIEWS_OBJECT__", env.get("SNOWFLAKE_SEMANTIC_COLUMN_VIEWS_TABLE", "LATEST_COLUMN_VIEWS"))
        .replace("__SEMANTIC_NATIVE_VIEWS_OBJECT__", env.get("SNOWFLAKE_SEMANTIC_NATIVE_VIEWS_TABLE", "LATEST_NATIVE_VIEWS"))
        .replace(SOURCE_NAMESPACE, namespace)
    )


def render_agent_statement(agent_name: str, spec_text: str, namespace: str) -> str:
    qualified_name = f"{namespace}.{agent_name}"
    profile = f'{{"display_name":"{agent_name}"}}'
    return (
        f"CREATE OR REPLACE AGENT {qualified_name}\n"
        f"    PROFILE = '{profile}'\n"
        "    FROM SPECIFICATION\n"
        "    $$\n"
        f"{spec_text.rstrip()}\n"
        "    $$"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Deploy AGT_FIR_SYSTEM agent and supporting procedures."
    )
    parser.add_argument(
        "--env-file",
        default="services/sttm-builder/.env.local",
        help="Path to env file with Snowflake credentials.",
    )
    parser.add_argument(
        "--spec-file",
        default="infra/snowflake/agents/agent_spec_fir_system.yaml",
        help="Path to the FIR system agent spec YAML.",
    )
    parser.add_argument(
        "--skip-procedures",
        action="store_true",
        help="Skip procedure deployment (only deploy agent).",
    )
    parser.add_argument(
        "--skip-agent",
        action="store_true",
        help="Skip agent creation (only deploy procedures).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print SQL statements instead of executing.",
    )
    return parser.parse_args()


def check_prerequisites(connection, namespace, warehouse, env, require_tools=False):
    """Fail before replacing anything; standalone deployment never resumes tasks."""
    projections = {
        'TBL_FIR_AGENT_ADMISSION': 'ADMISSION_KEY',
        'TBL_FIR_AGENT_BUDGET_LEDGER': 'WORK_SCOPE,EXPIRES_AT',
        'TBL_FIR_RUN_EVIDENCE': 'UPLOAD_REQUEST_ID,PROCESSING_GENERATION,CONTEXT_KEY',
        'TBL_FIR_RUN_OUTCOMES': 'DETAIL',
        'TBL_FIR_PRECOMPUTE_CONTEXTS': 'PRECOMPUTE_ID,SEMANTIC_HASH,SEMANTIC_SNAPSHOT,ATTEMPT_COUNT',
        'TBL_FIR_PRECOMPUTE_RUN_EVIDENCE': 'RUN_ID,PRECOMPUTE_ID,EVIDENCE_CONTEXT_ID',
        'TBL_AGENT_FIR_360': 'FIR_RECORD_ID,EVIDENCE_CONTEXT_ID,SOURCE_EVENT_TYPE',
        'TBL_FIR_CONTEXT_EVIDENCE': 'SEMANTIC_HASH,EVIDENCE_STATUS,EVIDENCE_PAYLOAD',
        'TBL_FIR_EVIDENCE_ITEMS': 'EVIDENCE_ID,SOURCE_HASH',
        'TBL_FIR_INFERENCE_GOALS': 'VERSION,STATUS',
        'TBL_WORKBENCH_INFERENCES': 'PROJECT_ID,CONTEXT_KEY,PROVENANCE',
        'TBL_SEMANTIC_BUNDLE_VERSIONS': 'WORKSPACE_CONTEXT_KEY,WORKSPACE_CONTEXT_HASH',
        'TBL_FIR_AGENT_RECOMMENDATIONS': 'BUNDLE_VERSION_ID,CONTEXT_KEY',
        'TBL_SQL_UPLOAD_REQUESTS': 'PROCESSING_ID,REQUEST_PAYLOAD',
        'TBL_FIR_LEARNING_JOBS': 'WORK_SCOPE',
        'TBL_FIR_LEARNING_WORK_ITEMS': 'PAYLOAD',
        'TBL_FIR_RUN_OBSERVABILITY': 'RESULT_VALIDATION_STATUS',
        'TBL_FIR_STREAM_DRAIN': 'STREAM_NAME,DRAINED_AT',
    }
    with connection.cursor() as cursor:
        for table, columns in projections.items():
            cursor.execute(f'SELECT {columns} FROM {namespace}.{table} LIMIT 0')
        cursor.execute(f"SELECT COUNT(*) FROM {namespace}.TBL_FIR_AGENT_ADMISSION WHERE ADMISSION_KEY='agent'")
        if cursor.fetchone()[0] != 1:
            raise RuntimeError('Install the additive FIR schema and admission lock before standalone deployment.')
        semantic_namespace = render_sql('__SEMANTIC_REGISTRY_NAMESPACE__', namespace, warehouse, env)
        for token in ('TABLE', 'COLUMN', 'NATIVE'):
            name = render_sql(f'__SEMANTIC_{token}_VIEWS_OBJECT__', namespace, warehouse, env)
            qualified = name if name.count('.') == 2 else f'{semantic_namespace}.{name}'
            columns = {'TABLE': 'VIEW_ID,FQN,DATABASE_NAME,SCHEMA_NAME,TABLE_NAME,SEMANTIC_VIEW,GENERATED_AT',
                       'COLUMN': 'COLUMN_NAME,DATABASE_NAME,SCHEMA_NAME,TABLE_NAME,ATTRIBUTE_VIEW',
                       'NATIVE': '*'}[token]
            cursor.execute(f'SELECT {columns} FROM {qualified} LIMIT 0')
        if require_tools:
            import re
            spec = (PROJECT_ROOT / 'infra/snowflake/agents/agent_spec_fir_system.yaml').read_text()
            grants = (PROJECT_ROOT / 'infra/snowflake/fir_system/grants/fir_grants.sql').read_text()
            for signature in re.findall(r'GRANT USAGE ON PROCEDURE (__STTM_METADATA_NAMESPACE__\.SP_FIR_\w+\([^;]*?\))', grants):
                if signature.split('.')[-1].split('(')[0] in spec:
                    cursor.execute('DESCRIBE PROCEDURE ' + render_sql(signature, namespace, warehouse, env))
            cursor.execute(f'SELECT * FROM {namespace}.VW_FIR_ACTIVE_EVIDENCE LIMIT 0')
            cursor.execute(f'SELECT * FROM {namespace}.VW_FIR_VERIFIED_OUTCOMES LIMIT 0')


def main() -> None:
    args = parse_args()
    env_path = PROJECT_ROOT / args.env_file
    spec_path = PROJECT_ROOT / args.spec_file

    if not env_path.exists():
        print(f"ERROR: env file not found: {env_path}", file=sys.stderr)
        sys.exit(1)
    if not spec_path.exists():
        print(f"ERROR: spec file not found: {spec_path}", file=sys.stderr)
        sys.exit(1)

    env = load_env_file(env_path)
    namespace = f"{env['SNOWFLAKE_DATABASE']}.{env['SNOWFLAKE_SCHEMA']}"
    warehouse = env["SNOWFLAKE_WAREHOUSE"]

    print(f"Namespace: {namespace}")
    print(f"Warehouse: {warehouse}")
    print()

    statements: list[tuple[str, str]] = []

    # 1. Deploy supporting procedures
    if not args.skip_procedures:
        proc_files = [
            ("FIR_ADMISSION_GUARDS_AND_RUNNER", "infra/snowflake/fir_system/procedures/sp-fir-run-agent-native.sql"),
            ("SP_FIR_INVOKE_AGENT", "infra/snowflake/fir_system/procedures/sp-fir-invoke-agent.sql"),
            ("SP_FIR_ENRICH_CONTEXT", "infra/snowflake/fir_system/procedures/sp-fir-enrich-context.sql"),
            ("SP_FIR_STREAM_KEEPALIVE", "infra/snowflake/fir_system/procedures/sp-fir-stream-keepalive.sql"),
            ("SP_FIR_READ_DOCUMENTS", "infra/snowflake/fir_system/procedures/sp-fir-read-documents.sql"),
            ("SP_FIR_READ_PENDING_RECORDS", "infra/snowflake/fir_system/procedures/sp-fir-read-pending-records.sql"),
            ("SP_FIR_READ_SEMANTIC_EVIDENCE", "infra/snowflake/fir_system/procedures/sp-fir-read-semantic-evidence.sql"),
            ("SP_FIR_STORE_INFERENCE", "infra/snowflake/fir_system/procedures/sp-fir-store-inference.sql"),
            ("SP_FIR_STORE_RECOMMENDATION", "infra/snowflake/fir_system/procedures/sp-fir-store-recommendation.sql"),
            ("SP_FIR_RECORD_NO_CHANGE", "infra/snowflake/fir_system/procedures/sp-fir-record-no-change.sql"),
            ("SP_FIR_PRECOMPUTE_FROM_SEMANTIC_VIEW", "infra/snowflake/fir_system/procedures/sp-fir-precompute-from-semantic-view.sql"),
            ("SP_FIR_PRECOMPUTE_PERMUTATIONS", "infra/snowflake/fir_system/procedures/sp-fir-precompute-permutations.sql"),
        ]
        for label, rel_path in proc_files:
            sql_path = PROJECT_ROOT / rel_path
            if not sql_path.exists():
                raise RuntimeError(f"Required FIR deployment file is missing: {sql_path}")
            raw_sql = sql_path.read_text()
            rendered = render_sql(raw_sql, namespace, warehouse, env)
            statements.append((label, rendered))

    # 2. Deploy agent
    if not args.skip_agent:
        spec_text = render_sql(spec_path.read_text(), namespace, warehouse, env)
        agent_stmt = render_agent_statement("AGT_FIR_SYSTEM", spec_text, namespace)
        statements.append(("AGT_FIR_SYSTEM", agent_stmt))

    # Restrict grants to this deployer's FIR objects and the configured owner.
    # No task activation, account grants, or unrelated service configuration.
    import re
    grants = (PROJECT_ROOT / 'infra/snowflake/fir_system/grants/fir_grants.sql').read_text()
    deployed = {label for label, _ in statements} | {'SP_FIR_RUN_AGENT_NATIVE'}
    for statement in re.findall(r'GRANT [^;]+;', grants):
        if any(f'.{name}(' in statement or f'.{name} ' in statement for name in deployed):
            statements.append(('FIR scoped grant', render_sql(statement, namespace, warehouse, env)))
    if not args.skip_procedures:
        for name in ('VW_FIR_PRECOMPUTE_ELIGIBLE','VW_FIR_SCOPED_EVIDENCE',
                     'VW_FIR_ACTIVE_EVIDENCE','VW_FIR_VERIFIED_OUTCOMES'):
            statements.append(('FIR guard grant', f'GRANT SELECT ON VIEW {namespace}.{name} TO ROLE {env["SNOWFLAKE_ROLE"]}'))

    if args.dry_run:
        for label, sql in statements:
            print(f"-- ═══ {label} ═══")
            print(sql)
            print(";")
            print()
        return

    # Connect and execute
    connect_kwargs: dict[str, str] = {
        "account": env["SNOWFLAKE_ACCOUNT"],
        "user": env["SNOWFLAKE_USER"],
        "role": env["SNOWFLAKE_ROLE"],
        "warehouse": warehouse,
        "database": env["SNOWFLAKE_DATABASE"],
        "schema": env["SNOWFLAKE_SCHEMA"],
    }
    host = env.get("SNOWFLAKE_HOST", "").strip()
    if host:
        connect_kwargs["host"] = host
    authenticator = env.get("SNOWFLAKE_AUTHENTICATOR", "").strip().lower()
    if authenticator == "externalbrowser":
        connect_kwargs["authenticator"] = "externalbrowser"
    else:
        connect_kwargs["password"] = env["SNOWFLAKE_PASSWORD"]

    connection = snowflake.connector.connect(**connect_kwargs)
    try:
        check_prerequisites(connection, namespace, warehouse, env, require_tools=args.skip_procedures)
        for label, sql in statements:
            print(f"→ Deploying {label}...")
            for cursor in connection.execute_stream(StringIO(sql), remove_comments=True):
                cursor.close()
            print(f"  ✓ {label} deployed")
        print()
        print(f"All components deployed to {namespace}")
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
