"""Conservative canonical families and dry-run inventory; no model-generated rules."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Any

VERSION = "exact_contract_v1"


def canonical_key(payload: dict[str, Any]) -> str:
    # Exact strings intentionally distinguish quoted identities, aliases and
    # literal/null semantics. False negatives are safer than an unsafe merge.
    contract = {key: deepcopy(payload.get(key)) for key in (
        "scope", "target_contract", "source_system_profile", "source_compatibility_signature",
        "mapping_recipe", "relationship_dependencies", "derived_dependencies",
        "query_shaping_dependencies", "applicability_conditions", "exclusions",
    )}
    if payload.get("scope") in {"project", "mapping"}:
        contract["project_id"] = payload.get("project_id")
    if payload.get("scope") == "mapping":
        contract["sttm_id"] = payload.get("sttm_id")
    contract["version"] = VERSION
    return "canonical_" + hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":"),
                                                  default=str).encode("utf-8")).hexdigest()


def consolidation_inventory(payloads: list[dict[str, Any]]) -> dict[str, Any]:
    """Report equivalent validated families; never mutate or authorize a backfill."""
    families: dict[str, list[str]] = {}
    excluded = []
    for payload in payloads:
        if (payload.get("validation_status") not in {"accepted", "validated", "published"}
                or payload.get("superseded_by") or payload.get("contradiction_count")
                or not payload.get("target_contract") or not payload.get("mapping_recipe")):
            excluded.append(payload.get("pattern_id"))
            continue
        families.setdefault(canonical_key(payload), []).append(str(payload["pattern_id"]))
    return {"version": VERSION, "dry_run": True, "families": families, "excluded_ids": excluded,
            "mergeable_family_count": sum(len(set(ids)) > 1 for ids in families.values())}