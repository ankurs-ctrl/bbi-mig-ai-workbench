"""Regressions from UAT mapping 3802: CTE alias reads, comma-joined target keys, fenced specialist JSON."""
import json

import pytest

from app.core.automap_retrieval import AutoMapContext, reference_parts
from tests.unit.core.test_automap_retrieval import payload, request


def derived_alias_payload():
    value = payload(description_size=0)
    context = value["context"]
    derived = {"database": "DERIVED", "schema": "DERIVED", "table": "derived_x"}
    context["semantic_context"].append({"table": derived, "semantic_model": {
        "derived_source_id": "derived_x",
        "attributes": [{"name": "CITY", "business_meaning": "Household mailing city"}]}})
    context["relation_graph"]["nodes"].append({
        "relation_id": "derived_x", "kind": "DERIVED_SOURCE", "alias": "jimshh_cte",
        "derived_source_id": "derived_x", "sql_text": "SELECT X47 AS CITY, X47 AS ZIP FROM D.S.A",
        "output_columns": [{"name": "CITY", "data_type": "TEXT"}, {"name": "ZIP", "data_type": "TEXT"}]})
    return value


@pytest.mark.parametrize("read_via,cite_via", [("derived_x", "jimshh_cte"), ("jimshh_cte", "derived_x"),
                                              ("jimshh_cte", "jimshh_cte")])
def test_cte_alias_and_derived_relation_id_share_exact_reads(read_via, cite_via):
    store = AutoMapContext(derived_alias_payload())
    assert set(store._relations("jimshh_cte")) == set(store._relations("derived_x"))
    store.read(request(store, "column", relation=read_via, column="CITY"), max_bytes=12000)
    missing = store.missing_reads("NAME0", {"source_attributes": [f"{cite_via}.CITY"]})
    assert not [item for item in missing if item.startswith(("source semantics", "unknown source"))]


def test_column_absent_from_sparse_semantic_projection_is_still_readable():
    # ZIP exists in the node output but not in the derived semantic model.
    store = AutoMapContext(derived_alias_payload())
    store.read(request(store, "column", relation="jimshh_cte", column="ZIP"), max_bytes=12000)
    missing = store.missing_reads("NAME0", {"source_attributes": ["jimshh_cte.ZIP"]})
    assert not [item for item in missing if item.startswith(("source semantics", "unknown source"))]


def test_unread_alias_column_still_requires_an_exact_read():
    store = AutoMapContext(derived_alias_payload())
    assert "source semantics:jimshh_cte.CITY" in store.missing_reads("NAME0", {"source_attributes": ["jimshh_cte.CITY"]})


def test_transformation_resolves_alias_to_the_graph_node_not_semantic_projection():
    store = AutoMapContext(derived_alias_payload())
    assert store.primary_owner("jimshh_cte") == store.primary_owner("derived_x") == "derived_x"
    assert store.primary_owner("a") == "D.S.A"


@pytest.mark.parametrize("value", ["REFERRAL__C, SOURCEFORREFERRAL", "a.(", "'unterminated"])
def test_malformed_reference_is_a_value_error_not_a_batch_crash(value):
    with pytest.raises(ValueError):
        reference_parts(value)


def test_fenced_specialist_envelope_is_parsed_with_strict_checks():
    from app.core.automap_specialist import _completed_model_envelope
    body = {"status": "completed", "agent": "TRANSFORMATION_AGENT", "result": {"rules": []}}
    assert _completed_model_envelope("Here is the result:\n```json\n" + json.dumps(body) + "\n```")["result"] == {"rules": []}
    with pytest.raises(ValueError):
        _completed_model_envelope('```json\n{"status":"failed","status":"completed"}\n```')
