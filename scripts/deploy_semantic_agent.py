#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
from pathlib import Path

import snowflake.connector


SOURCE_NAMESPACE = "FFP_HDP_CRM_MIG_DB_DEV.SCH_STTM_METADATA"


def load_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in env_path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def render_sql(raw_sql: str, namespace: str, warehouse: str) -> str:
    rendered = raw_sql.replace(SOURCE_NAMESPACE, namespace)
    rendered = rendered.replace("__STTM_METADATA_NAMESPACE__", namespace)
    rendered = rendered.replace("__WAREHOUSE_NAME__", warehouse)
    return re.sub(
        r"CREATE TABLE(?! IF NOT EXISTS)\s+",
        "CREATE TABLE IF NOT EXISTS ",
        rendered,
        flags=re.IGNORECASE,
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
    parser = argparse.ArgumentParser(description="Deploy the AGT_SEMANTIC_MODEL_V2 agent spec to Snowflake.")
    parser.add_argument(
        "--env-file",
        default="services/sttm-builder/.env.local",
        help="Path to the backend env file with Snowflake credentials.",
    )
    parser.add_argument(
        "--spec-file",
        default="infra/snowflake/agents/agent_spec_semantic_model_v2.yaml",
        help="Path to the semantic agent spec YAML.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    env = load_env_file(Path(args.env_file))
    semantic_database = env.get("SNOWFLAKE_SEMANTIC_VIEWS_DATABASE", "").strip()
    semantic_schema = env.get("SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA", "").strip()
    namespace = (
        f"{semantic_database or env['SNOWFLAKE_DATABASE']}."
        f"{semantic_schema or env['SNOWFLAKE_SCHEMA']}"
    )
    spec_text = render_sql(
        Path(args.spec_file).read_text(),
        namespace,
        env["SNOWFLAKE_WAREHOUSE"],
    )
    statement = render_agent_statement("AGT_SEMANTIC_MODEL_V2", spec_text, namespace)

    connect_kwargs: dict[str, str] = {
        "account": env["SNOWFLAKE_ACCOUNT"],
        "user": env["SNOWFLAKE_USER"],
        "role": env["SNOWFLAKE_ROLE"],
        "warehouse": env["SNOWFLAKE_WAREHOUSE"],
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
        with connection.cursor() as cursor:
            cursor.execute(statement)
        print(f"Deployed {namespace}.AGT_SEMANTIC_MODEL_V2")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
