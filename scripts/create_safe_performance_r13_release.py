#!/usr/bin/env python3
"""Build the cumulative R13 safe-performance client overlay from R12."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BASE_DIR = ROOT / "release-packages/20260804-caller-runtime-resilience-client-avd-r12-cumulative-r7"
NAME = "20260805-safe-performance-client-avd-r13-cumulative-r7"
OUT_DIR = ROOT / "release-packages" / NAME
ZIP_NAME = f"bbi-mig-ai-workbench-{NAME}.zip"
DOCS = ["README_CLIENT_AVD.md", "CLIENT_ENV_DELTA.md"]

R13_FILES = {
    "frontend/Dockerfile",
    "frontend/src/api/routes.ts",
    "frontend/src/app/sttm/builder/[id]/mapping/page.tsx",
    "frontend/src/app/sttm/builder/[id]/page.tsx",
    "frontend/src/app/sttm/builder/[id]/summary/page.tsx",
    "frontend/src/app/sttm/builder/layout.tsx",
    "frontend/src/app/sttm/builder/new/mapping/page.tsx",
    "frontend/src/app/sttm/builder/new/summary/page.tsx",
    "frontend/src/data/mock/db.ts",
    "frontend/src/features/dashboard/NewMappingDialog.tsx",
    "frontend/src/features/layout/app-header.tsx",
    "frontend/src/features/sttm/context/sttm-builder-context.tsx",
    "frontend/src/features/sttm/shared/saved-sttm-loader.tsx",
    "frontend/src/features/sttm/source-target/add-derived-modal.tsx",
    "frontend/src/features/sttm/source-target/table-relationship-flow.tsx",
    "frontend/src/features/sttm/store/sttm-builder-slice.ts",
    "frontend/src/features/sttm/types/sttm.types.ts",
    "frontend/src/services/dbService.ts",
    "infra/snowflake/agentic_tools/sp-get-table-relationship.sql",
    "infra/snowflake/client_admin_setup_template.sql",
    "infra/snowflake/create-table-ddl.sql",
    "infra/snowflake/env/client.env.example",
    "infra/snowflake/env/dev.env.example",
    "infra/snowflake/fir_system/grants/fir_grants.sql",
    "infra/snowflake/fir_system/procedures/sp-fir-get-agent-recommendations.sql",
    "infra/snowflake/fir_system/tables/fir_v2_schema.sql",
    "infra/snowflake/migrations/20260805_safe_performance.sql",
    "infra/snowflake/service-specs/automap-worker.yaml.tmpl",
    "infra/snowflake/service-specs/sttm-builder.yaml.tmpl",
    "infra/snowflake/service-specs/webapp.yaml.tmpl",
    "infra/snowflake/setup-caller-grants.sql",
    "scripts/bootstrap_sttm_metadata_infra.ps1",
    "scripts/bootstrap_sttm_metadata_infra.py",
    "scripts/deploy_spcs_client_snow.sh",
    "scripts/deploy_spcs_client_snow_safe.ps1",
    "scripts/render_spcs_spec.py",
    "scripts/report_workbench_performance.py",
    "services/sttm-builder/.env.example",
    "services/sttm-builder/Dockerfile",
    "services/sttm-builder/app/api/__init__.py",
    "services/sttm-builder/app/api/deps.py",
    "services/sttm-builder/app/core/async_jobs.py",
    "services/sttm-builder/app/core/config.py",
    "services/sttm-builder/app/core/conversation_memory.py",
    "services/sttm-builder/app/core/cortex_completion.py",
    "services/sttm-builder/app/core/fir_asset_resolver.py",
    "services/sttm-builder/app/core/learning_retrieval.py",
    "services/sttm-builder/app/core/mapping_sql.py",
    "services/sttm-builder/app/core/performance.py",
    "services/sttm-builder/app/core/prepared_context.py",
    "services/sttm-builder/app/core/project_service.py",
    "services/sttm-builder/app/core/semantic_context.py",
    "services/sttm-builder/app/core/semantic_knowledge_resolver.py",
    "services/sttm-builder/app/core/snowflake.py",
    "services/sttm-builder/app/core/table_selection.py",
    "services/sttm-builder/app/core/warehouse_routing.py",
    "services/sttm-builder/app/main.py",
    "services/sttm-builder/app/routers/diagnostics.py",
    "services/sttm-builder/app/routers/prepared_context.py",
    "services/sttm-builder/app/routers/projects.py",
    "services/sttm-builder/app/routers/table_selection.py",
    "services/sttm-builder/app/routers/upload.py",
    "services/sttm-builder/app/schema/prepared_context.py",
    "services/sttm-builder/app/schema/project.py",
    "services/sttm-builder/app/schema/table_selection.py",
}


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def source_paths(manifest_path: Path) -> set[str]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {
        item["path"]
        for item in manifest["files"]
        if "/" in item["path"]
        and not item["path"].startswith("release-packages/")
        and "/tests/" not in item["path"]
    }


def main() -> int:
    paths = source_paths(BASE_DIR / "MANIFEST.json") | R13_FILES
    missing = sorted(path for path in paths if not (ROOT / path).is_file())
    if missing:
        raise SystemExit(f"Missing cumulative source files: {missing}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ordered = sorted(paths)
    zip_path = OUT_DIR / ZIP_NAME
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for relative in ordered:
            archive.write(ROOT / relative, relative)
        for name in DOCS:
            archive.write(OUT_DIR / name, name)

    with zipfile.ZipFile(zip_path) as archive:
        bad = archive.testzip()
        if bad:
            raise SystemExit(f"ZIP integrity failure at {bad}")
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise SystemExit("ZIP contains duplicate paths")

    packaged = [*(ROOT / path for path in ordered), *(OUT_DIR / name for name in DOCS)]
    manifest = {
        "release": NAME,
        "baseline": "20260724-warehouse-cost-rollover-client-avd-r7",
        "upgrades_from": "20260804-caller-runtime-resilience-client-avd-r12-cumulative-r7",
        "includes": [
            "R8 workbench reliability",
            "R9 SQL-to-FIR bundle",
            "R10 mapping hydration and project values",
            "R11 agent workflow production hardening",
            "R12 caller-runtime resilience",
            "R13 safe, cost-controlled performance implementation",
        ],
        "zip": ZIP_NAME,
        "file_count": len(packaged),
        "size_bytes": zip_path.stat().st_size,
        "sha256": digest(zip_path),
        "files": [
            {
                "path": path.name if path.parent == OUT_DIR else path.relative_to(ROOT).as_posix(),
                "size_bytes": path.stat().st_size,
                "sha256": digest(path),
            }
            for path in packaged
        ],
    }
    (OUT_DIR / "MANIFEST.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    (OUT_DIR / "MANIFEST.txt").write_text(
        "\n".join(
            [
                f"Release: {NAME}",
                f"Baseline: {manifest['baseline']}",
                f"Upgrade from: {manifest['upgrades_from']}",
                f"ZIP: {ZIP_NAME}",
                f"Files: {manifest['file_count']}",
                f"Size: {manifest['size_bytes']} bytes",
                f"SHA-256: {manifest['sha256']}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({key: value for key, value in manifest.items() if key != "files"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
