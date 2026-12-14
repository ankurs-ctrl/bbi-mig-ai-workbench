"""Typed application tools. Native Cortex registration is a separate capability gate."""
from __future__ import annotations

from typing import Any

READ_CONTEXT = "ReadAutoMapContext"
SEARCH_EVIDENCE = "SearchMappingEvidence"
READ_EVIDENCE = "ReadMappingEvidence"


def tool_manifest() -> list[dict[str, Any]]:
    return [
        {"name": READ_CONTEXT, "execution": "application", "operation": "multi_read",
         "description": "Read exact prepared semantics, profiles, contracts or CTE/population dependencies. Not arbitrary SQL.",
         "read_operations": ["column", "columns", "profile", "contract", "dependency"]},
        {"name": SEARCH_EVIDENCE, "execution": "application", "operation": "multi_read",
         "description": "Discover relevant history for owned targets under backend scope; selected precedent is primary.",
         "read_operations": ["discover"], "additional_operation": "search_more",
         "search_arguments": ["targets", "reason", "query", "rejected_ids"], "max_additional_rounds": 2},
        {"name": READ_EVIDENCE, "execution": "application", "operation": "multi_read",
         "description": "Read canonical target-owned evidence categories discovered or selected for this snapshot.",
         "read_operations": ["evidence"]},
    ]


def normalize_delegation(delegation: dict[str, Any], snapshot_hash: str) -> dict[str, Any]:
    if delegation.get("tool") == SEARCH_EVIDENCE and delegation.get("operation") == "search_more":
        from app.core.automap_policy import SEARCH_REASONS
        required = {"tool", "snapshot_hash", "operation", "targets", "reason"}
        if (not required <= set(delegation) or set(delegation) - required - {"query", "rejected_ids"}
                or delegation.get("snapshot_hash") != snapshot_hash
                or delegation.get("reason") not in SEARCH_REASONS
                or not isinstance(delegation.get("targets"), list)
                or not 1 <= len(delegation["targets"]) <= 64
                or any(not isinstance(target, str) or not target for target in delegation["targets"])
                or not isinstance(delegation.get("query", ""), str) or len(delegation.get("query", "")) > 1000):
            raise ValueError("Invalid bounded search-more delegation")
        rejected = delegation.get("rejected_ids", [])
        if not isinstance(rejected, list) or len(rejected) > 64 or any(not isinstance(item, str) or not item for item in rejected):
            raise ValueError("Invalid alternative rejection list")
        return {**delegation, "targets": sorted(set(delegation["targets"])),
                "query": " ".join(delegation.get("query", "").split()), "rejected_ids": sorted(set(rejected))}
    if (set(delegation) != {"tool", "snapshot_hash", "operation", "reads"}
            or delegation.get("snapshot_hash") != snapshot_hash
            or delegation.get("operation") != "multi_read"):
        raise ValueError("Invalid application-tool snapshot delegation")
    reads = delegation.get("reads")
    if not isinstance(reads, list) or not 1 <= len(reads) <= 64:
        raise ValueError("Tool requires 1-64 exact reads")
    tool = delegation["tool"]
    if tool != "AUTO_MAP_CONTEXT":
        spec = next((item for item in tool_manifest() if item["name"] == tool), None)
        if spec is None or any(not isinstance(item, dict) or item.get("operation") not in spec["read_operations"] for item in reads):
            raise ValueError("Unsupported operation for application tool")
    return {**delegation, "tool": "AUTO_MAP_CONTEXT"}