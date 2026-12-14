from copy import deepcopy

from app.core.automap_policy import POLICY_VERSION
from app.core.automap_retrieval import AutoMapContext, encoded
from tests.unit.core.test_automap_retrieval import payload, request


def focused_payload():
    value = payload(description_size=0)
    value["context"]["learning_context"]["automap_policy_version"] = POLICY_VERSION
    value["context"]["selected_columns_by_table"] = {"D.S.A": ["X47"]}
    return value


def test_current_uploaded_rows_match_unquoted_case_without_merging_quoted_names():
    value = focused_payload()
    value["context"]["workspace_context"] = {"mapping_rows": [
        {"target_column": "Name0", "expression": "TO_DATE(a.X47)", "rule": "Custom"},
        {"target_column": '"name0"', "expression": "different quoted column"},
        {"target_column": '"NAME0"', "expression": "same Snowflake identity"},
    ]}
    rows = AutoMapContext(value).manifest()["context"]["current_mapping_rows"]
    assert [row["target_column"] for row in rows] == ["Name0", '"NAME0"']
    assert rows[0]["expression"] == "TO_DATE(a.X47)"


def test_learning_applicability_reads_nested_profiles_and_explicit_derived_grain():
    from app.core.sttm_builder import STTMBuilderService
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest
    value = focused_payload()
    value["context"]["learning_context"] = None
    value["context"]["semantic_context"][0]["semantic_model"] = {
        "attribute_semantic_model":[{"name":"X47", "data_type":"TEXT", "semantic_role":"LEGAL_NAME"}],
        "semantic_model":{"grain":"One customer", "attributes":[{"name":"X47", "description":"Legal name"}]},
    }
    value["context"]["relation_graph"]["nodes"].append({
        "relation_id":"derived-id", "alias":"household", "kind":"CTE", "grain":"One household",
        "output_columns":[{"name":"FullName", "data_type":"TEXT"}],
        "column_semantics":[{"name":"FullName", "semantic_role":"HOUSEHOLD_NAME"}],
    })
    _, profiles, _, _ = STTMBuilderService._learning_retrieval_inputs(
        STTMBuilderEnvelopeRequest.model_validate(value), "D.S.T")
    indexed = {item["physical_name"]:item for item in profiles}
    assert indexed["D.S.A.X47"]["type"] == "TEXT"
    assert indexed["D.S.A.X47"]["semantic_role"] == "LEGAL_NAME"
    assert indexed["D.S.A.X47"]["grain"] == "One customer"
    assert indexed["household.FullName"]["type"] == "TEXT"
    assert indexed["household.FullName"]["grain"] == "One household"
    assert not indexed["a.X47"].get("grain")
    assert not any(item.startswith("D.S.T.") for item in indexed)


def test_one_registry_preserves_selection_aliases_and_values_without_resolved_literals():
    value = focused_payload()
    saved = deepcopy(value)
    store = AutoMapContext(value)
    manifest = store.manifest()
    retrieval = manifest["context"]["auto_map_retrieval"]
    registry = retrieval["relation_registry"]
    assert registry["D.S.A"]["columns"]["X47"]["selected"]
    assert "a" in registry["D.S.A"]["aliases"]
    assert registry["D.S.A"]["selectable"]
    assert not {"column_catalog", "relation_aliases", "table_contracts"} & set(retrieval)
    assert "selected_columns_by_table" not in encoded(manifest)
    assert "resolved_value" not in encoded(manifest)
    assert "$FirmID" in encoded(manifest)
    assert value == saved


def test_focused_semantics_include_yaml_samples_for_semantic_decisions():
    value = focused_payload()
    value["context"]["semantic_context"][0]["semantic_model"]["attributes"][0]["sample_values"] = ["private"]
    store = AutoMapContext(value)
    column = store.read(request(store, "column", relation="a", column="X47"), max_bytes=12000)
    assert "Legal appellation" in encoded(column)
    assert "private" in encoded(column)
    profile = store.read(request(store, "profile", relation="a", column="X47"), max_bytes=12000)
    assert "private" in encoded(profile)
    assert value["context"]["semantic_context"][0]["semantic_model"]["attributes"][0]["sample_values"] == ["private"]
    assert profile["complete"]


def test_small_table_contract_is_not_lost_in_focused_registry():
    value = focused_payload()
    model = value["context"]["semantic_context"][0]["semantic_model"]
    model.pop("pk_detection")
    model["description"] = "Billing address only"
    registry = AutoMapContext(value).manifest()["context"]["auto_map_retrieval"]["relation_registry"]
    assert "Billing address only" in encoded(registry["D.S.A"]["contract"])
    assert "One customer" in encoded(registry["D.S.A"]["contract"])


def test_contradiction_only_record_is_mandatory_and_target_owned():
    value = focused_payload()
    value["context"]["learning_context"]["target_mapping_patterns"] = [
        {"pattern": {"pattern_id": "foreign", "target_contract": {"target_column": "OTHER"}, "contradiction_count": 1}},
        {"pattern": {"pattern_id": "owned", "target_contract": {"target_column": "NAME0"}, "contradiction_count": 1}},
    ]
    store = AutoMapContext(value)
    store.manifest()
    store.discover_batch(lambda targets: {target: {"evidence": {}, "diagnostics": {"status": "no_match"}}
                                         for target in targets})
    assert "mandatory_negative_evidence" in store.mandatory_categories("NAME0")
    assert "mandatory evidence:mandatory_negative_evidence" in store.missing_reads("NAME0", {})
    result = store.read(request(store, "evidence", target="NAME0", category="mandatory_negative_evidence"), max_bytes=12000)
    assert "foreign" not in encoded(result)
    assert "owned" in encoded(result)
    assert "foreign" not in store.evidence_ids("NAME0")


def test_target_ui_requirements_remain_in_exact_target_semantics():
    value = focused_payload()
    value["data"]["attributes"][0].update(target_data_type="VARCHAR(40)", target_description="Required legal name")
    store = AutoMapContext(value)
    manifest = store.manifest()
    assert "Required legal name" not in encoded(manifest)
    column = store.read(request(store, "column", relation="D.S.T", column="NAME0"), max_bytes=12000)
    assert "Required legal name" in encoded(column) and "VARCHAR(40)" in encoded(column)


def test_population_projection_preserves_clauses_and_exact_original_is_readable():
    value = focused_payload()
    sql = "WITH filtered AS (SELECT X47 FROM D.S.A WHERE ACTIVE = 1) SELECT X47 AS NAME0 FROM filtered WHERE X47 IS NOT NULL QUALIFY ROW_NUMBER() OVER (ORDER BY X47) = 1"
    value["context"]["workspace_context"] = {"raw_mapping_sql": sql, "filters": {"base_query_sql": sql}}
    value["context"]["relation_graph"]["nodes"].append({"relation_id": "filtered", "alias": "filtered", "kind": "CTE",
        "sql_text": "SELECT X47 FROM D.S.A WHERE ACTIVE = 1", "parent_relation_ids": ["a"],
        "output_columns": [{"name": "X47", "description": "Large unrelated catalog"}]})
    value["context"]["workspace_context"]["driving_relation_id"] = "filtered"
    store = AutoMapContext(value)
    store.manifest()
    population = store.read(request(store, "dependency", relation_id="workspace"), max_bytes=12000)
    assert "QUALIFY ROW_NUMBER()" in encoded(population) and "WHERE NOT X47 IS NULL" in encoded(population)
    assert "AS NAME0" not in encoded(population)
    assert "derived dependency:filtered" in store.missing_reads("NAME0", {})
    dependency = store.read(request(store, "dependency", relation_id="filtered"), max_bytes=12000)
    assert "WHERE ACTIVE = 1" in encoded(dependency) and "Large unrelated catalog" not in encoded(dependency)
    original = store.read(request(store, "dependency", relation_id="workspace:original"), max_bytes=12000)
    assert sql in str(original)
    assert store.original["context"]["workspace_context"]["raw_mapping_sql"] == sql


def test_focused_recipe_deferred_audit_is_exact_and_required_only_for_cited_recipe():
    value = focused_payload()
    store = AutoMapContext(value)
    body = {"history": ["Verbatim provenance evidence" * 100]}
    store.evidence["NAME0"]["canonical_target_mapping_patterns"] = [{"pattern": {
        "pattern_id": "admitted", "target_contract": {"target_column": "NAME0"},
        "mapping_recipe": {"expression": "TRIM(a.X47)"}, "enrichment_audit": body}}]
    store.read(request(store, "evidence", target="NAME0", category="canonical_target_mapping_patterns"), max_bytes=12000)
    projected = store._evidence_projection("NAME0", "canonical_target_mapping_patterns")
    assert projected[0]["pattern"]["mapping_recipe"]["expression"] == "TRIM(a.X47)"
    identity = projected[0]["pattern"]["enrichment_audit"]["exact_dependency_id"]
    assert "derived dependency:" + identity not in store.missing_reads("NAME0", {})
    assert "derived dependency:" + identity in store.missing_reads("NAME0", {"used_learning_ids": ["admitted"]})
    exact = store.read(request(store, "dependency", relation_id=identity), max_bytes=12000)
    assert "Verbatim provenance evidence" in encoded(exact)
    assert store.historical_dependencies[identity] == body