import pytest

from app.core.agent_payload_budget import AgentPayloadBudgetError
from app.core.automap_tools import normalize_delegation
from app.core.automap_retrieval import AutoMapContext, encoded
from tests.unit.core.test_automap_retrieval import payload


def test_application_tool_names_are_typed_and_snapshot_scoped():
    request = {"tool": "SearchMappingEvidence", "snapshot_hash": "exact", "operation": "multi_read",
               "reads": [{"operation": "discover", "target": "NAME0"}]}
    assert normalize_delegation(request, "exact")["tool"] == "AUTO_MAP_CONTEXT"
    with pytest.raises(ValueError):
        normalize_delegation(request, "foreign")
    with pytest.raises(ValueError):
        normalize_delegation({**request, "tool": "ReadAutoMapContext"}, "exact")


def test_aggregate_multi_read_is_bounded_and_oversize_input_has_no_read_side_effect():
    store = AutoMapContext(payload(description_size=10000))
    operations = [{"operation": "column", "relation": "D.S.A", "column": "X47"}] * 3
    request = {"tool": "AUTO_MAP_CONTEXT", "snapshot_hash": store.snapshot_hash,
               "operation": "multi_read", "reads": operations}
    with pytest.raises(AgentPayloadBudgetError):
        store.read_many(request, max_bytes=12000, max_total_bytes=3000)
    assert not store.reads
    response = store.read_many(request, max_bytes=12000, max_total_bytes=12000)
    assert len(encoded(response).encode()) <= 12000


def test_aggregate_final_error_rolls_back_completed_read_state(monkeypatch):
    store = AutoMapContext(payload(description_size=0))
    original = store._bounded
    def fail_aggregate(value, max_bytes):
        if isinstance(value, dict) and value.get("operation") == "multi_read":
            raise AgentPayloadBudgetError("aggregate")
        return original(value, max_bytes)
    monkeypatch.setattr(store, "_bounded", fail_aggregate)
    with pytest.raises(AgentPayloadBudgetError):
        store.read_many({"tool": "AUTO_MAP_CONTEXT", "snapshot_hash": store.snapshot_hash, "operation": "multi_read",
                         "reads": [{"operation": "column", "relation": "a", "column": "X47"}]}, max_bytes=12000)
    assert not store.reads and not store.pages_read and not store.cursors


def test_exact_read_rejects_irrelevant_identity_arguments_before_any_content():
    store = AutoMapContext(payload(description_size=0))
    with pytest.raises(ValueError, match="typed"):
        store.read_many({"tool": "AUTO_MAP_CONTEXT", "snapshot_hash": store.snapshot_hash, "operation": "multi_read",
            "reads": [{"operation": "column", "relation": "a", "column": "X47", "target": "foreign"}]}, max_bytes=12000)
    assert not store.reads