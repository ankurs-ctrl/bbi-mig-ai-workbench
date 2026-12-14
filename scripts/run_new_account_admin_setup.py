#!/usr/bin/env python3
"""
Admin setup for new Snowflake account FVEVNBL-WE10932.
Creates:
  1. Database + schema
  2. Warehouse (COMPUTE_WH)
  3. Network rule + External Access Integration (egress)
  4. Custom OAuth Security Integration
  5. Password secrets for OAuth client credentials and session keys

Run once as ACCOUNTADMIN.
"""

from __future__ import annotations

import getpass
import sys

import snowflake.connector

# ── Connection ────────────────────────────────────────────────────────────────
ACCOUNT   = "fvevnbl-we10932"
USER      = "ankurs"
PASSWORD  = "Sinhaankur@1211"
ROLE      = "ACCOUNTADMIN"
WAREHOUSE = "COMPUTE_WH"

# ── Target namespace ──────────────────────────────────────────────────────────
DATABASE = "BBI_WORKBENCH_DB"
SCHEMA   = "SCH_WORKBENCH"

# ── Object names ──────────────────────────────────────────────────────────────
NETWORK_RULE         = f"{DATABASE}.{SCHEMA}.AI_WORKBENCH_SNOWFLAKE_EGRESS_RULE"
EGRESS_INTEGRATION   = "AI_WORKBENCH_EGRESS_INTEGRATION"
OAUTH_INTEGRATION    = "WORKBENCH_OAUTH_INTEGRATION"
OAUTH_CLIENT_SECRET  = f"{DATABASE}.{SCHEMA}.STTM_BUILDER_OAUTH_CLIENT_CREDENTIALS"
OAUTH_SESSION_SECRET = f"{DATABASE}.{SCHEMA}.STTM_BUILDER_OAUTH_SESSION_KEYS"

# Session keys (same values written to client.env)
SESSION_SECRET     = "UFBoseLmu2ZbClNRFsJtsThX2hv02J1sQKJqRazb9eJhx0o9HDI8KHFIwD69Z1Mh"
ENCRYPTION_KEY     = "ZPkAnpIQSJv6JtDyijH99VxjF8SZQF5o3ReQvL1pk2I="

# Snowflake account hostname (used in the egress network rule)
ACCOUNT_HOST = f"{ACCOUNT}.snowflakecomputing.com"

# OAuth redirect — placeholder; update after first deploy returns real endpoint
OAUTH_REDIRECT_URI = "https://placeholder.snowflakecomputing.app/api/v1/auth/callback"


def exec_sql(cur, label: str, sql: str) -> list:
    print(f"  [RUN] {label}")
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        print(f"  [OK]  {label}")
        return rows
    except Exception as e:
        print(f"  [ERR] {label}: {e}", file=sys.stderr)
        raise


def main() -> None:
    print(f"Connecting to {ACCOUNT} as {USER} …")
    conn = snowflake.connector.connect(
        account=ACCOUNT,
        user=USER,
        password=PASSWORD,
        role=ROLE,
        session_parameters={"QUOTED_IDENTIFIERS_IGNORE_CASE": "true"},
    )
    cur = conn.cursor()
    print("Connected.\n")

    # 1. Core database / schema / warehouse
    print("==> Step 1: database, schema, warehouse")
    exec_sql(cur, "CREATE DATABASE", f"CREATE DATABASE IF NOT EXISTS {DATABASE}")
    exec_sql(cur, "CREATE SCHEMA",   f"CREATE SCHEMA IF NOT EXISTS {DATABASE}.{SCHEMA}")
    exec_sql(cur, "USE ROLE",        f"USE ROLE {ROLE}")
    exec_sql(cur, "CREATE WAREHOUSE",
        f"""
        CREATE WAREHOUSE IF NOT EXISTS {WAREHOUSE}
          WAREHOUSE_SIZE = 'XSMALL'
          AUTO_SUSPEND   = 60
          AUTO_RESUME    = TRUE
        """)
    exec_sql(cur, "GRANT USAGE ON DB to ACCOUNTADMIN",
        f"GRANT USAGE ON DATABASE {DATABASE} TO ROLE {ROLE}")
    exec_sql(cur, "GRANT USAGE ON SCHEMA to ACCOUNTADMIN",
        f"GRANT USAGE ON SCHEMA {DATABASE}.{SCHEMA} TO ROLE {ROLE}")
    print()

    # 2. Compute pool (needed before service deploy but created here for completeness)
    print("==> Step 2: compute pools")
    exec_sql(cur, "CREATE COMPUTE POOL AI_WORKBENCH_POOL",
        """
        CREATE COMPUTE POOL IF NOT EXISTS AI_WORKBENCH_POOL
          MIN_NODES = 1
          MAX_NODES = 1
          INSTANCE_FAMILY = CPU_X64_S
          AUTO_RESUME = TRUE
          AUTO_SUSPEND_SECS = 3600
        """)
    exec_sql(cur, "CREATE COMPUTE POOL AI_WORKBENCH_AUTOMAP_POOL",
        """
        CREATE COMPUTE POOL IF NOT EXISTS AI_WORKBENCH_AUTOMAP_POOL
          MIN_NODES = 1
          MAX_NODES = 2
          INSTANCE_FAMILY = CPU_X64_S
          AUTO_RESUME = TRUE
          AUTO_SUSPEND_SECS = 3600
        """)
    exec_sql(cur, "GRANT BIND SERVICE ENDPOINT",
        f"GRANT BIND SERVICE ENDPOINT ON ACCOUNT TO ROLE {ROLE}")
    print()

    # 3. Image repository and deploy stage
    print("==> Step 3: image repository + deploy stage")
    exec_sql(cur, "CREATE IMAGE REPOSITORY",
        f"CREATE IMAGE REPOSITORY IF NOT EXISTS {DATABASE}.{SCHEMA}.AI_WORKBENCH_IMAGES")
    exec_sql(cur, "CREATE DEPLOY STAGE",
        f"""
        CREATE STAGE IF NOT EXISTS {DATABASE}.{SCHEMA}.AI_WORKBENCH_DEPLOY_STAGE
          DIRECTORY = (ENABLE = FALSE)
        """)
    print()

    # 4. Egress: network rule + external access integration
    print("==> Step 4: egress network rule + external access integration")
    exec_sql(cur, "CREATE NETWORK RULE",
        f"""
        CREATE OR REPLACE NETWORK RULE {NETWORK_RULE}
          TYPE       = HOST_PORT
          MODE       = EGRESS
          VALUE_LIST = ('{ACCOUNT_HOST}:443')
        """)
    try:
        exec_sql(cur, "CREATE EXTERNAL ACCESS INTEGRATION",
            f"""
            CREATE OR REPLACE EXTERNAL ACCESS INTEGRATION {EGRESS_INTEGRATION}
              ALLOWED_NETWORK_RULES = ({NETWORK_RULE})
              ENABLED               = TRUE
            """)
        exec_sql(cur, "GRANT USAGE ON INTEGRATION",
            f"GRANT USAGE ON INTEGRATION {EGRESS_INTEGRATION} TO ROLE {ROLE}")
    except Exception as e:
        print(f"  [SKIP] External Access Integration skipped: {e}", file=sys.stderr)
        print("  NOTE: This account may be a trial account. Upgrade to a paid account to enable egress.")
    print()

    # 5. Custom OAuth Security Integration
    print("==> Step 5: custom OAuth security integration")
    exec_sql(cur, "CREATE SECURITY INTEGRATION",
        f"""
        CREATE OR REPLACE SECURITY INTEGRATION {OAUTH_INTEGRATION}
          TYPE                        = OAUTH
          ENABLED                     = TRUE
          OAUTH_CLIENT                = CUSTOM
          OAUTH_CLIENT_TYPE           = 'CONFIDENTIAL'
          OAUTH_REDIRECT_URI          = '{OAUTH_REDIRECT_URI}'
          OAUTH_ISSUE_REFRESH_TOKENS  = TRUE
          OAUTH_REFRESH_TOKEN_VALIDITY = 7776000
        """)

    # Retrieve the auto-generated client_id / client_secret
    rows = exec_sql(cur, "DESC SECURITY INTEGRATION",
        f"DESC SECURITY INTEGRATION {OAUTH_INTEGRATION}")
    oauth_client_id     = ""
    oauth_client_secret = ""
    for row in rows:
        prop, val = row[0], row[1]
        if prop == "OAUTH_CLIENT_ID":
            oauth_client_id = val
        elif prop == "OAUTH_CLIENT_SECRET":
            oauth_client_secret = val

    if oauth_client_id and oauth_client_secret:
        print(f"  OAuth client_id:     {oauth_client_id}")
        print(f"  OAuth client_secret: {oauth_client_secret[:6]}…(redacted)")
    else:
        print("  WARNING: Could not auto-retrieve OAuth client_id/secret — check DESC output manually.")
    print()

    # 6. Password secrets
    print("==> Step 6: password secrets")
    exec_sql(cur, "CREATE OAUTH CLIENT SECRET",
        f"""
        CREATE OR REPLACE SECRET {OAUTH_CLIENT_SECRET}
          TYPE     = PASSWORD
          USERNAME = '{oauth_client_id}'
          PASSWORD = '{oauth_client_secret}'
        """)
    exec_sql(cur, "CREATE SESSION KEYS SECRET",
        f"""
        CREATE OR REPLACE SECRET {OAUTH_SESSION_SECRET}
          TYPE     = PASSWORD
          USERNAME = '{SESSION_SECRET}'
          PASSWORD = '{ENCRYPTION_KEY}'
        """)
    exec_sql(cur, "GRANT READ on client secret",
        f"GRANT READ ON SECRET {OAUTH_CLIENT_SECRET} TO ROLE {ROLE}")
    exec_sql(cur, "GRANT READ on session secret",
        f"GRANT READ ON SECRET {OAUTH_SESSION_SECRET} TO ROLE {ROLE}")
    print()

    # 7. Artifact stage
    print("==> Step 7: artifact stage")
    exec_sql(cur, "CREATE ARTIFACT STAGE",
        f"""
        CREATE STAGE IF NOT EXISTS {DATABASE}.{SCHEMA}.AI_WORKBENCH_ARTIFACTS
          DIRECTORY = (ENABLE = FALSE)
          COMMENT = 'Content-addressed workbench artifacts.'
        """)
    print()

    # Summary
    print("=" * 72)
    print("Admin setup COMPLETE.")
    print()
    print(f"  Account:              {ACCOUNT}")
    print(f"  Database:             {DATABASE}")
    print(f"  Schema:               {SCHEMA}")
    print(f"  Egress integration:   {EGRESS_INTEGRATION}")
    print(f"  OAuth integration:    {OAUTH_INTEGRATION}")
    print(f"  OAuth client_id:      {oauth_client_id}")
    print(f"  OAuth client secret stored in: {OAUTH_CLIENT_SECRET}")
    print(f"  Session keys stored in:        {OAUTH_SESSION_SECRET}")
    print()
    print("Next steps:")
    print("  1. Run bootstrap_client_spcs_tools.sh to install Snow CLI")
    print("  2. Run configure_client_snow_connection.sh to create the Snow CLI connection")
    print("  3. Run bootstrap_sttm_metadata_infra.sh to deploy tables/procs/agents")
    print("  4. Run deploy_spcs_client_snow.sh to build, push, and start the SPCS service")
    print("  5. After deploy, update SNOWFLAKE_OAUTH_REDIRECT_URI in client.env with the")
    print("     real public endpoint and ALTER SECURITY INTEGRATION accordingly")
    print("=" * 72)

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
