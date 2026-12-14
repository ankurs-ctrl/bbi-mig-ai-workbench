"""Opt-in local acceptance capture; never includes transport credentials or headers."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import uuid


def capture(stage: str, value: dict, *, correlation_id: str | None = None) -> str | None:
    directory = os.getenv("WORKBENCH_LOCAL_MODEL_AUDIT_DIR", "")
    if not directory or os.getenv("APP_ENV", "").lower() != "local":
        return None
    root = Path(directory)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Local model audit requires an existing absolute private directory")
    identifier = correlation_id or uuid.uuid4().hex
    if len(identifier) != 32 or any(character not in "0123456789abcdef" for character in identifier):
        raise ValueError("Invalid local audit identity")
    if stage not in {"request", "response"}:
        raise ValueError("Invalid local audit stage")
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    artifact = {"audit_id": identifier, "stage": stage, "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "chars": len(text), "bytes": len(text.encode()), "payload": value}
    with (root / f"{identifier}.{stage}.json").open("x", encoding="utf-8") as output:
        json.dump(artifact, output, ensure_ascii=False, default=str)
    return identifier