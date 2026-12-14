#!/usr/bin/env python3
"""Build the cumulative R10 client overlay from the deployed R9/R7 baseline."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BASE_DIR = ROOT / "release-packages/20260728-sql-fir-bundle-client-avd-r9-cumulative-r7"
NAME = "20260731-project-values-mapping-hydration-client-avd-r10-cumulative-r7"
OUT_DIR = ROOT / "release-packages" / NAME
ZIP_NAME = f"bbi-mig-ai-workbench-{NAME}.zip"
DOCS = ["README_CLIENT_AVD.md", "CLIENT_ENV_DELTA.md"]
BASELINE = "20260724-warehouse-cost-rollover-client-avd-r7"
UPGRADES_FROM = "20260728-sql-fir-bundle-client-avd-r9-cumulative-r7"
INCLUDES = [
    "R8 workbench reliability",
    "R9 SQL-to-FIR bundle",
    "R10 target hydration fix and project-scoped values",
]

R10_FILES = {
    "frontend/src/api/axiosInstance.ts",
    "frontend/src/api/routes.ts",
    "frontend/src/app/attributes/page.tsx",
    "frontend/src/app/sttm/builder/new/mapping/page.tsx",
    "frontend/src/components/ui/aia-auto-complete.tsx",
    "frontend/src/features/attributes/AttributesPage.tsx",
    "frontend/src/features/attributes/attributes-data.ts",
    "frontend/src/features/attributes/attributes-header.tsx",
    "frontend/src/features/attributes/attributes-table.tsx",
    "frontend/src/features/attributes/delete-attribute-modal.tsx",
    "frontend/src/features/attributes/import-attributes-modal.tsx",
    "frontend/src/features/attributes/new-attribute-modal.tsx",
    "frontend/src/features/dashboard/NewMappingDialog.tsx",
    "frontend/src/features/layout/app-sidebar-types.ts",
    "frontend/src/features/layout/app-sidebar.tsx",
    "frontend/src/features/mappings/AllMappingsPage.tsx",
    "frontend/src/features/projects/ProjectDetailPage.tsx",
    "frontend/src/features/projects/ProjectsPage.tsx",
    "frontend/src/features/projects/project-card.tsx",
    "frontend/src/features/sttm/context/workbench-context.ts",
    "frontend/src/features/sttm/mapping/cells/mapping-source-columns-cell.tsx",
    "frontend/src/features/sttm/mapping/mapping-utils.ts",
    "frontend/src/features/sttm/mapping/source-target-attribute-mapping.tsx",
    "frontend/src/features/sttm/store/sttm-builder-slice.ts",
    "frontend/src/features/sttm/summary/dbt-conversion-tab.tsx",
    "frontend/src/features/sttm/summary/summary-workspace.tsx",
    "frontend/src/features/sttm/types/sttm.types.ts",
    "frontend/src/services/projectService.ts",
    "frontend/src/types/api-contract.ts",
    "frontend/src/utils/icons.ts",
    "infra/snowflake/client_admin_setup_template.sql",
    "infra/snowflake/create-table-ddl.sql",
    "infra/snowflake/env/client.env.example",
    "infra/snowflake/env/dev.env.example",
    "infra/snowflake/migrations/20260731_project_attributes.sql",
    "scripts/bootstrap_sttm_metadata_infra.py",
    "services/sttm-builder/.env.example",
    "services/sttm-builder/app/core/config.py",
    "services/sttm-builder/app/core/learning_retrieval.py",
    "services/sttm-builder/app/core/mapping_knowledge_projector.py",
    "services/sttm-builder/app/core/mapping_sql.py",
    "services/sttm-builder/app/core/project_service.py",
    "services/sttm-builder/app/routers/projects.py",
    "services/sttm-builder/app/schema/mapping_sql.py",
    "services/sttm-builder/app/schema/project.py",
    "services/sttm-builder/app/schema/sttm_builder.py",
    "services/sttm-builder/app/schema/workspace_context.py",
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
        if "/" in item["path"] and not item["path"].startswith("release-packages/")
    }


def main() -> int:
    paths = source_paths(BASE_DIR / "MANIFEST.json")
    paths.update(R10_FILES)
    missing = sorted(path for path in paths if not (ROOT / path).is_file())
    if missing:
        raise SystemExit(f"Missing cumulative source files: {missing}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = OUT_DIR / ZIP_NAME
    ordered = sorted(paths)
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
        "baseline": BASELINE,
        "upgrades_from": UPGRADES_FROM,
        "includes": INCLUDES,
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
