#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect or clear the local Snowflake API snapshot cache.")
    parser.add_argument("action", choices=("status", "clear"))
    parser.add_argument("--directory", default=".dev-cache/snowflake-api")
    args = parser.parse_args()
    directory = Path(args.directory).expanduser().resolve()
    if args.action == "clear":
        if directory.exists():
            shutil.rmtree(directory)
        print(f"Cleared {directory}")
        return
    files = list(directory.glob("*.json")) if directory.exists() else []
    total_bytes = sum(item.stat().st_size for item in files)
    created = []
    for item in files:
        try:
            created.append(float(json.loads(item.read_text())["created_at"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    print(json.dumps({
        "directory": str(directory),
        "entries": len(files),
        "size_bytes": total_bytes,
        "oldest": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(min(created))) if created else None,
        "newest": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(max(created))) if created else None,
    }, indent=2))


if __name__ == "__main__":
    main()
