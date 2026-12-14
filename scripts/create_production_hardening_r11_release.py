#!/usr/bin/env python3
"""Build the cumulative R11 client overlay from the cumulative R10 release."""

from __future__ import annotations

import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
R10_SCRIPT = ROOT / "scripts/create_project_values_r10_release.py"
spec = importlib.util.spec_from_file_location("r10_release_builder", R10_SCRIPT)
if spec is None or spec.loader is None:
    raise SystemExit(f"Unable to load {R10_SCRIPT}")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)

base.BASE_DIR = ROOT / "release-packages/20260731-project-values-mapping-hydration-client-avd-r10-cumulative-r7"
base.NAME = "20260801-agent-workflow-production-hardening-client-avd-r11-cumulative-r7"
base.OUT_DIR = ROOT / "release-packages" / base.NAME
base.ZIP_NAME = f"bbi-mig-ai-workbench-{base.NAME}.zip"
base.UPGRADES_FROM = "20260731-project-values-mapping-hydration-client-avd-r10-cumulative-r7"
base.INCLUDES = [
    "R8 workbench reliability",
    "R9 SQL-to-FIR bundle",
    "R10 target hydration fix and project-scoped values",
    "R11 agent workflow production hardening",
]

R11_FILES = {
    "frontend/src/api/routes.ts",
    "frontend/src/app/sttm/builder/new/mapping/page.tsx",
    "frontend/src/features/attributes/AttributesPage.tsx",
    "frontend/src/features/sttm/context/sttm-builder-context.tsx",
    "frontend/src/features/sttm/store/sttm-builder-slice.ts",
    "frontend/src/services/dbService.ts",
    "frontend/src/types/api-contract.ts",
    "infra/snowflake/agents/agent_spec_source_mapping.yaml",
    "infra/snowflake/agents/agent_spec_sttm_builder.yaml",
    "infra/snowflake/agents/agent_spec_transformation_rule.yaml",
    "infra/snowflake/client_admin_setup_template.sql",
    "infra/snowflake/create-table-ddl.sql",
    "infra/snowflake/env/client.env.example",
    "infra/snowflake/env/dev.env.example",
    "infra/snowflake/migrations/20260801_agent_artifact_jobs.sql",
    "scripts/bootstrap_sttm_metadata_infra.py",
    "services/sttm-builder/app/api/deps.py",
    "services/sttm-builder/app/core/agent_artifact_jobs.py",
    "services/sttm-builder/app/core/auto_mapping_proxy.py",
    "services/sttm-builder/app/core/mapping_sql.py",
    "services/sttm-builder/app/core/project_service.py",
    "services/sttm-builder/app/core/sttm_builder.py",
    "services/sttm-builder/app/routers/dbt_conversion.py",
    "services/sttm-builder/app/routers/test_case_generation.py",
    "services/sttm-builder/app/routers/upload.py",
    "services/sttm-builder/app/schema/mapping_sql.py",
}

base.R10_FILES.update(R11_FILES)

if __name__ == "__main__":
    raise SystemExit(base.main())
