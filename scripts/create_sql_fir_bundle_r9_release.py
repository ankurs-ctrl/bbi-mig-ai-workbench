#!/usr/bin/env python3
"""Build and validate the source-only client AVD SQL-to-FIR r9 overlay."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RELEASE_NAME = "20260728-sql-fir-bundle-client-avd-r9"
RELEASE_DIR = ROOT / "release-packages" / RELEASE_NAME
ZIP_NAME = f"bbi-mig-ai-workbench-{RELEASE_NAME}.zip"
BASELINE = "20260727-workbench-latest-client-avd-r8"

FILES = """
frontend/src/api/routes.ts
frontend/src/app/sttm/builder/new/mapping/page.tsx
frontend/src/features/dashboard/NewMappingDialog.tsx
frontend/src/features/sttm/context/sttm-builder-context.tsx
frontend/src/features/sttm/mapping/cells/mapping-source-columns-cell.tsx
frontend/src/features/sttm/mapping/source-target-attribute-mapping.tsx
frontend/src/features/sttm/mapping/sql-bundle-review-panel.tsx
frontend/src/features/sttm/mapping/sql-upload-workspace.ts
frontend/src/features/sttm/source-target/derived-workspace-list.tsx
frontend/src/features/sttm/source-target/relationship-layout.ts
frontend/src/features/sttm/source-target/source-target-db-selection.tsx
frontend/src/features/sttm/store/sttm-builder-slice.ts
frontend/src/features/sttm/types/sttm.types.ts
frontend/src/services/recommendationService.ts
infra/snowflake/agents/agent_spec_fir_system.yaml
infra/snowflake/create-table-ddl.sql
infra/snowflake/env/client.env.example
infra/snowflake/env/dev.env.example
infra/snowflake/fir_system/grants/fir_grants.sql
infra/snowflake/fir_system/procedures/sp-agent-learning-helpers.sql
infra/snowflake/fir_system/procedures/sp-fir-enrich-context.sql
infra/snowflake/fir_system/procedures/sp-fir-invoke-agent.sql
infra/snowflake/fir_system/procedures/sp-fir-process-learning-queue.sql
infra/snowflake/fir_system/procedures/sp-fir-read-documents.sql
infra/snowflake/fir_system/procedures/sp-fir-read-semantic-evidence.sql
infra/snowflake/fir_system/procedures/sp-fir-score-recommendations.sql
infra/snowflake/fir_system/procedures/sp-fir-store-recommendation.sql
infra/snowflake/fir_system/streams/fir_streams.sql
infra/snowflake/fir_system/tables/fir_v2_linking_schema.sql
infra/snowflake/fir_system/tables/fir_v2_schema.sql
infra/snowflake/fir_system/tasks/fir_tasks.sql
infra/snowflake/fir_system/tasks/fir_tasks_resume.sql
infra/snowflake/migrations/20260723_warehouse_routing_conversation_artifacts.sql
infra/snowflake/scripts/deploy-fir-system.sh
infra/snowflake/service-specs/automap-worker.yaml.tmpl
infra/snowflake/service-specs/sttm-builder.yaml.tmpl
scripts/bootstrap_sttm_metadata_infra.py
scripts/bootstrap_sttm_metadata_infra.ps1
scripts/manage_client_fir_learning.py
scripts/manage_client_fir_learning.ps1
scripts/deploy_spcs_client_snow.sh
scripts/deploy_spcs_client_snow_safe.ps1
services/sttm-builder/.env.example
services/sttm-builder/app/api/__init__.py
services/sttm-builder/app/api/deps.py
services/sttm-builder/app/core/bundle_curation.py
services/sttm-builder/app/core/config.py
services/sttm-builder/app/core/conversation_memory.py
services/sttm-builder/app/core/fir_asset_resolver.py
services/sttm-builder/app/core/fir_document_ingestion.py
services/sttm-builder/app/core/project_service.py
services/sttm-builder/app/core/recommendation_actions.py
services/sttm-builder/app/core/semantic_context.py
services/sttm-builder/app/core/sql_parser.py
services/sttm-builder/app/core/target_mapping_patterns.py
services/sttm-builder/app/routers/bundle_curation.py
services/sttm-builder/app/routers/fir_learning.py
services/sttm-builder/app/routers/recommendation_actions.py
services/sttm-builder/app/routers/upload.py
services/sttm-builder/app/schema/bundle_curation.py
services/sttm-builder/app/schema/fir_patterns.py
services/sttm-builder/app/schema/recommendation_actions.py
services/sttm-builder/tests/unit/core/test_bundle_curation.py
services/sttm-builder/tests/unit/core/test_evernest_reliability.py
services/sttm-builder/tests/unit/core/test_fir_observability_sql.py
services/sttm-builder/tests/unit/core/test_project_service_autosave_fir.py
services/sttm-builder/tests/unit/core/test_recommendation_actions.py
services/sttm-builder/tests/unit/core/test_semantic_bundle_composer.py
services/sttm-builder/tests/unit/core/test_sql_parser_fir.py
services/sttm-builder/tests/unit/core/test_target_mapping_cross_crm.py
services/sttm-builder/tests/unit/core/test_target_mapping_job_idempotency.py
docs/CLIENT_FIR_LEARNING_CLI.md
""".strip().splitlines()

PACKAGE_DOCS = [
    f"release-packages/{RELEASE_NAME}/README_CLIENT_AVD.md",
    f"release-packages/{RELEASE_NAME}/CLIENT_ENV_DELTA.md",
    f"release-packages/{RELEASE_NAME}/R8_COMPARISON.md",
]

FORBIDDEN_PARTS = {".git", ".next", "node_modules", ".venv", "__pycache__"}
FORBIDDEN_NAMES = {".env", ".env.local", "client.env", "Dockerfile"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    paths = [ROOT / relative for relative in [*FILES, *PACKAGE_DOCS]]
    missing = [str(path.relative_to(ROOT)) for path in paths if not path.is_file()]
    if missing:
        raise SystemExit(f"Missing release files: {missing}")
    for path in paths:
        relative = path.relative_to(ROOT)
        if any(part in FORBIDDEN_PARTS for part in relative.parts):
            raise SystemExit(f"Forbidden release path: {relative}")
        if path.name in FORBIDDEN_NAMES:
            raise SystemExit(f"Forbidden release file: {relative}")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = RELEASE_DIR / ZIP_NAME
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for path in paths:
            relative = path.relative_to(ROOT)
            archive_name = (
                path.name
                if relative.parts[:2] == ("release-packages", RELEASE_NAME)
                else relative.as_posix()
            )
            archive.write(path, archive_name)

    with zipfile.ZipFile(zip_path) as archive:
        bad = archive.testzip()
        if bad:
            raise SystemExit(f"ZIP integrity failure at {bad}")
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise SystemExit("ZIP contains duplicate paths")

    manifest = {
        "release": RELEASE_NAME,
        "baseline": BASELINE,
        "zip": ZIP_NAME,
        "file_count": len(paths),
        "size_bytes": zip_path.stat().st_size,
        "sha256": sha256(zip_path),
        "files": [
            {
                "path": (
                    path.name
                    if path.relative_to(ROOT).parts[:2]
                    == ("release-packages", RELEASE_NAME)
                    else path.relative_to(ROOT).as_posix()
                ),
                "size_bytes": path.stat().st_size,
                "sha256": sha256(path),
            }
            for path in paths
        ],
    }
    (RELEASE_DIR / "MANIFEST.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    (RELEASE_DIR / "MANIFEST.txt").write_text(
        "\n".join(
            [
                f"Release: {RELEASE_NAME}",
                f"Baseline: {BASELINE}",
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
