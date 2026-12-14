#!/usr/bin/env python3
"""Build the cumulative source overlay from client AVD r7 through r9."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
R8_DIR = ROOT / "release-packages/20260727-workbench-latest-client-avd-r8"
R9_DIR = ROOT / "release-packages/20260728-sql-fir-bundle-client-avd-r9"
NAME = "20260728-sql-fir-bundle-client-avd-r9-cumulative-r7"
OUT_DIR = ROOT / "release-packages" / NAME
ZIP_NAME = f"bbi-mig-ai-workbench-{NAME}.zip"
DOCS = ["README_CLIENT_AVD.md", "CLIENT_ENV_DELTA.md"]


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
    }


def main() -> int:
    paths = source_paths(R8_DIR / "MANIFEST.json")
    paths.update(source_paths(R9_DIR / "MANIFEST.json"))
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
        "baseline": "20260724-warehouse-cost-rollover-client-avd-r7",
        "includes": [
            "20260727-workbench-latest-client-avd-r8",
            "20260728-sql-fir-bundle-client-avd-r9",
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
