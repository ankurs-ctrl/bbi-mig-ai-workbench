import json

import pytest

from app.core.agent_payload_budget import (
    AgentPayloadBudgetError,
    budget_agent_payload,
)


def _large_envelope(size: int) -> dict:
    target = "HOUSEHOLD_ID"
    filler = "semantic evidence " + ("x" * size)
    return {
        "contract_version": "1.0",
        "request_id": "req-1",
        "operation": "auto_map",
        "data": {
            "intent": "auto_map",
            "message": "Map the selected target using approved evidence.",
            "attributes": [{"target_attribute": target}],
            "previous_response": {"body": filler, "artifact_id": "old-response"},
        },
        "context": {
            "source_tables": ["DB.SRC.CONTACTS"],
            "target_table": "DB.TGT.HOUSEHOLDS",
            "relationships": [
                {
                    "left_table": "DB.SRC.CONTACTS",
                    "right_table": "DB.SRC.FAMILIES",
                    "condition": "CONTACTS.ID = FAMILIES.CONTACT_ID",
                    "confidence": 0.96,
                }
            ],
            "workspace_context": {
                "mapping_rows": [
                    {
                        "target_column": target,
                        "source_column": "CONTACTS.ID",
                        "transformation": "TO_VARCHAR(CONTACTS.ID)",
                    }
                ],
                "conversation_history": [filler],
                "mapping_artifacts": [{"artifact_id": "artifact-1", "body": filler}],
            },
            "semantic_context": [
                {
                    "table_fqn": "DB.SRC.CONTACTS",
                    "semantic_model": {
                        "description": filler,
                        "attributes": [
                            {
                                "name": target,
                                "physical_column": "ID",
                                "evidence_id": "sem-evidence-1",
                                "confidence": 0.96,
                            },
                            *[
                                {"name": f"UNRELATED_{index}", "description": filler[:5000]}
                                for index in range(80)
                            ],
                        ],
                    },
                }
            ],
            "learning_context": {
                "fir_recommendations": [
                    {
                        "target_column": target,
                        "evidence_ids": ["fir-evidence-1"],
                        "confidence": 0.91,
                        "rationale": "Approved household identifier precedent.",
                        "transformation": "TO_VARCHAR(CONTACTS.ID)",
                    },
                    *[
                        {"target_column": f"OTHER_{index}", "body": filler[:8000]}
                        for index in range(50)
                    ],
                ],
                "correction_history": [
                    {
                        "target_column": target,
                        "evidence_id": "correction-1",
                        "rationale": "Keep the source identifier as text.",
                    }
                ],
                "target_mapping_patterns": [
                    {
                        "target_column": target,
                        "evidence_id": "pattern-1",
                        "transformation": "TO_VARCHAR(CONTACTS.ID)",
                    }
                ],
            },
            "execution_context": {
                "response": filler,
                "exact_fir_recommendations": [filler],
            },
        },
    }


@pytest.mark.parametrize("size", [650_000, 1_450_000, 1_700_000])
def test_large_envelopes_fit_and_preserve_target_evidence(size: int) -> None:
    result = budget_agent_payload(
        _large_envelope(size),
        max_chars=60_000,
        max_bytes=65_536,
    )

    assert len(result.text) <= 60_000
    assert len(result.text.encode("utf-8")) <= 65_536
    assert "fir-evidence-1" in result.text
    assert "correction-1" in result.text
    assert "pattern-1" in result.text
    assert "TO_VARCHAR(CONTACTS.ID)" in result.text
    assert "CONTACTS.ID = FAMILIES.CONTACT_ID" in result.text
    assert result.diagnostics["artifact_bodies_removed"] >= 2
    assert result.diagnostics["original_chars"] > result.diagnostics["final_chars"]


def test_previous_response_body_is_replaced_by_descriptor() -> None:
    result = budget_agent_payload(
        _large_envelope(1000),
        max_chars=60_000,
        max_bytes=65_536,
    )
    data = result.payload["data"]
    assert "previous_response" not in data
    assert data["artifact_refs"][0]["content_omitted"] is True
    assert "content_hash" in data["artifact_refs"][0]


def test_unicode_byte_budget_is_enforced() -> None:
    payload = _large_envelope(1000)
    payload["data"]["message"] = "界" * 30_000
    with pytest.raises(AgentPayloadBudgetError):
        budget_agent_payload(payload, max_chars=60_000, max_bytes=65_536)


def test_under_budget_request_keeps_structure_except_echoed_artifacts() -> None:
    payload = _large_envelope(10)
    payload["context"]["semantic_context"] = []
    payload["context"]["learning_context"] = {}
    payload["context"]["workspace_context"]["conversation_history"] = []
    result = budget_agent_payload(payload, max_chars=60_000, max_bytes=65_536)
    assert result.payload["operation"] == payload["operation"]
    assert result.payload["context"]["relationships"] == payload["context"]["relationships"]
    assert result.diagnostics["compacted"] is False
    json.loads(result.text)


def _bulky_pattern(column: str, rank: int) -> dict:
    """Shape of a live FIR pattern candidate: full CTE SQL, joins and query rules."""
    cte_sql = "SELECT " + ", ".join(f"CASE WHEN A.C{i} IS NULL THEN 'X' END AS C{i}" for i in range(400))
    return {
        "decision": "adapt_pattern",
        "compatibility_tier": 2,
        "pattern": {
            "pattern_id": f"pat-{column}-{rank}",
            "target_contract": {"target_column": column, "target_fqn": "DB.TGT.HOUSEHOLD"},
            "mapping_recipe": {"expression": f"TRIM(HH.{column})", "source_columns": [f"HH.{column}"]},
            "business_rationale": "Household precedent. " * 200,
            "content_hash": "h" * 64,
            "source_compatibility_signature": "s" * 64,
            "derived_dependencies": [
                {
                    "name": f"CTE_{index}",
                    "purpose": "Deduplicate households",
                    "sql_text": cte_sql,
                    "output_columns": [{"name": f"C{i}", "expression": "x" * 200} for i in range(60)],
                    "tables_referenced": ["DB.SRC.HOUSEHOLD", "DB.SRC.CONTACT"],
                    "grain_evidence": ["y" * 2000],
                }
                for index in range(8)
            ],
            "relationship_dependencies": [
                {"left_table": "DB.SRC.HOUSEHOLD", "right_table": "DB.SRC.CONTACT", "join_type": "LEFT",
                 "condition": "HH.ID = C.HOUSEHOLD_ID", "keys": ["ID"]}
                for _ in range(23)
            ],
            "query_shaping_dependencies": [
                {"rule_type": "filter", "description": "Active only", "sql_fragment": "WHERE ACTIVE = 1 " * 20}
                for _ in range(41)
            ],
        },
    }


def test_agent_pattern_compaction_keeps_recipe_and_dependency_names() -> None:
    from app.core.target_mapping_patterns import compact_candidate_for_agent

    candidate = _bulky_pattern("NAME", 0)
    compact = compact_candidate_for_agent(candidate)
    pattern = compact["pattern"]
    assert len(json.dumps(compact)) < len(json.dumps(candidate))
    assert pattern["business_rationale"] == candidate["pattern"]["business_rationale"]
    assert pattern["mapping_recipe"] == candidate["pattern"]["mapping_recipe"]
    assert pattern["target_contract"] == candidate["pattern"]["target_contract"]
    assert [item["name"] for item in pattern["derived_dependencies"]] == [f"CTE_{index}" for index in range(8)]
    assert pattern["derived_dependencies"][0]["output_columns"] == candidate["pattern"]["derived_dependencies"][0]["output_columns"]
    assert pattern["derived_dependencies"][0]["sql_text"] is None
    assert pattern["derived_dependencies"][0]["lineage_status"] == "candidate_requires_validation"
    assert pattern["relationship_dependencies"][0]["condition"] == "HH.ID = C.HOUSEHOLD_ID"
    assert "content_hash" not in pattern and "source_compatibility_signature" not in pattern
    assert candidate["pattern"]["derived_dependencies"][0]["sql_text"].startswith("SELECT")  # input untouched


def test_sixteen_column_auto_map_batch_keeps_a_pattern_for_every_column() -> None:
    from app.core.target_mapping_patterns import compact_candidate_for_agent

    columns = [f"COL_{index}" for index in range(16)]
    payload = _large_envelope(10)
    payload["data"]["attributes"] = [{"target_attribute": column} for column in columns]
    payload["context"]["relation_graph"] = {
        "nodes": [{"relation_id": "cte_0", "kind": "CTE", "alias": "CTE_0", "output_columns": [{"name": "C0"}]}],
        "edges": [],
    }
    payload["context"]["learning_context"]["target_mapping_patterns"] = [
        compact_candidate_for_agent(_bulky_pattern(column, rank)) for column in columns for rank in range(4)
    ] + [compact_candidate_for_agent(_bulky_pattern("NOT_IN_BATCH", 0))]
    result = budget_agent_payload(payload, max_chars=60_000, max_bytes=65_536)

    assert len(result.text) <= 60_000
    kept = result.payload["context"]["learning_context"]["target_mapping_patterns"]
    kept_columns = {item["pattern"]["target_contract"]["target_column"] for item in kept}
    assert kept_columns == set(columns)  # exact batch columns only, none dropped
    # Best-ranked precedent per column survives, not an arbitrary one.
    assert {f"pat-{column}-0" for column in columns} <= {item["pattern"]["pattern_id"] for item in kept}
    assert all(item["pattern"]["mapping_recipe"]["expression"].startswith("TRIM(") for item in kept)
    derived = kept[0]["pattern"]["derived_dependencies"]
    # A matching name alone cannot prove that two CTEs implement the same rule.
    assert derived[0]["in_source_prep"] is False
    assert all(item.get("in_source_prep") is False for item in derived[1:])
    assert "CASE WHEN A.C399" not in result.text


def test_legacy_cte_columns_do_not_prove_source_prep_equivalence() -> None:
    from app.core.agent_payload_budget import _prepared_relations, _resolve_pattern

    context = {
        "relation_graph": {
            "nodes": [
                {"relation_id": "agent_cte_0fa1", "kind": "DERIVED_SOURCE", "alias": "addresses_one_per_contacts_d7du3q",
                 "output_columns": [{"name": n} for n in ("CONTACT_ID", "STREET_ADDRESS", "CITY", "STATE", "ZIP")]},
                {"relation_id": "contacts", "kind": "PHYSICAL_TABLE", "alias": "contacts"},
            ]
        }
    }
    prepared = _prepared_relations(context)
    candidate = {"pattern": {"derived_dependencies": [
        # Legacy SQL name, dict-shaped columns and full SQL (pre-compaction shape).
        {"name": "BillingAddress", "sql_text": "SELECT " + "x, " * 5000,
         "output_columns": [{"name": "STREET_ADDRESS"}, {"name": "CITY"}, {"name": "STATE"}, {"name": "ZIP"}]},
        {"name": "addresses_one_per_contacts", "output_columns": []},
        {"name": "PetName", "output_columns": ["PET_NAME"], "tables_referenced": ["DB.SRC.PETS"]},
    ]}}
    derived = _resolve_pattern(candidate, prepared, emergency=False)["pattern"]["derived_dependencies"]

    assert derived[0]["in_source_prep"] is False
    assert derived[0]["sql_text"] == candidate["pattern"]["derived_dependencies"][0]["sql_text"]
    assert derived[1]["in_source_prep"] is False
    assert derived[2]["in_source_prep"] is False
    assert derived[2]["output_columns"] == ["PET_NAME"]
    assert derived[0]["lineage_complete"] is True


def _join(index: int) -> dict:
    return {
        "left_table": {"database": "DB", "schema": "SRC", "table": f"T{index}"},
        "right_table": {"database": "DB", "schema": "SRC", "table": f"T{index + 1}"},
        "join_type": "LEFT",
        "conditions": [{"left_column": "ID", "right_column": "PARENT_ID", "operator": "="}],
        "source": "USER_DEFINED",
    }


def test_repeated_join_lists_are_removed_and_patterns_survive_overflow() -> None:
    from app.core.target_mapping_patterns import compact_candidate_for_agent

    joins = [_join(index) for index in range(12)]
    payload = _large_envelope(10)
    payload["data"]["attributes"] = [{"target_attribute": column} for column in ("NAME", "ADDR1", "ADDR2", "ADDR3")]
    context = payload["context"]
    context["relationships"] = joins
    # Production shape: every table's semantic model repeats the full selected join list.
    context["semantic_context"] = [
        {"table_fqn": f"DB.SRC.T{index}", "semantic_model": {
            "description": "Table " + "d" * 400,
            "selected_ui_relationships": joins * 3,
            "attributes": [{"name": "ID", "is_primary_key": True, "summary": "s" * 200}],
        }}
        for index in range(16)
    ]
    context["relation_graph"] = {
        "nodes": [
            {"relation_id": f"t{index}", "kind": "PHYSICAL_TABLE", "alias": f"t{index}",
             "output_columns": [{"name": f"C{i}", "data_type": "TEXT", "is_primary_key": False, "summary": "x" * 60} for i in range(40)],
             "base_relation_ids": [f"DB.SRC.T{j}" for j in range(16)]}
            for index in range(16)
        ],
        "edges": [{"edge_id": f"e{index}"} for index in range(12)],
    }
    context["execution_context"] = {
        "relationships": joins, "derived_lineage": ["l" * 3000], "retrieved_learning_ids": ["id"] * 400,
        "semantic_bundle_summary": {"summary": "b" * 2400},
    }
    context["learning_context"]["target_mapping_patterns"] = [compact_candidate_for_agent(_bulky_pattern("NAME", 0))]
    context["learning_context"]["retrieved_learning_ids"] = [f"learning-{index}" for index in range(300)]

    result = budget_agent_payload(payload, max_chars=60_000, max_bytes=65_536)

    assert len(result.text) <= 60_000
    assert "selected_ui_relationships" not in result.text
    assert result.payload["context"]["relationships"] == joins
    patterns = result.payload["context"]["learning_context"]["target_mapping_patterns"]
    assert [item["pattern"]["target_contract"]["target_column"] for item in patterns] == ["NAME"]
    assert patterns[0]["pattern"]["mapping_recipe"]["expression"] == "TRIM(HH.NAME)"


def test_minimal_fallback_keeps_best_pattern_per_batch_column() -> None:
    from app.core.target_mapping_patterns import compact_candidate_for_agent

    payload = _large_envelope(10)
    payload["data"]["attributes"] = [{"target_attribute": "NAME"}, {"target_attribute": "OWNERID"}]
    # Required graph alone consumes most of a small budget, forcing the minimal payload.
    payload["context"]["relation_graph"] = {"nodes": [{"relation_id": "r", "kind": "PHYSICAL_TABLE", "alias": "r" * 20000}], "edges": []}
    payload["context"]["semantic_context"] = [{"table_fqn": "DB.SRC.T", "semantic_model": {"description": "z" * 300}}]
    payload["context"]["execution_context"]["unbounded_trace"] = "q" * 20000  # not compactable
    payload["context"]["learning_context"]["target_mapping_patterns"] = [
        compact_candidate_for_agent(_bulky_pattern(column, rank))
        for column in ("NAME", "OWNERID", "OTHER") for rank in range(3)
    ]
    result = budget_agent_payload(payload, max_chars=30_000, max_bytes=32_000)

    # The semantic bundle and the learned patterns travel together when they fit.
    assert result.payload["context"]["semantic_context"]
    patterns = result.payload["context"]["learning_context"]["target_mapping_patterns"]
    assert {p["pattern"]["target_contract"]["target_column"] for p in patterns} == {"NAME", "OWNERID"}
    assert {"pat-NAME-0", "pat-OWNERID-0"} <= {p["pattern"]["pattern_id"] for p in patterns}
    assert "unbounded_trace" not in result.text

    # A learned recipe without its source semantics must not silently be sent.
    payload["context"]["semantic_context"] = [
        {"table_fqn": f"DB.SRC.T{index}", "semantic_model": {"description": "z" * 300, "notes": str(index) + "n" * 1500}}
        for index in range(12)
    ]
    with pytest.raises(AgentPayloadBudgetError, match="Required semantic context"):
        budget_agent_payload(payload, max_chars=30_000, max_bytes=32_000)


def test_transformation_rule_accepts_no_precedent_as_unresolved() -> None:
    from app.schema.sttm_builder import TransformationRule

    rule = TransformationRule.model_validate(
        {"target_attribute": "NAME", "rule": "TRIM(x)", "precedent_decision": "no_precedent"}
    )
    assert rule.precedent_decision == "unresolved"


def test_agent_mapping_decisions_outside_contract_do_not_fail_the_batch() -> None:
    from app.schema.sttm_builder import AttributeMapping

    adapted = AttributeMapping.model_validate(
        {"source_attributes": ["DB.S.T.CITY"], "confidence_score": 0.9,
         "precedent_decision": "adapt_pattern", "pattern_decision": "adapt_precedent"}
    )
    assert adapted.precedent_decision == "unresolved"
    assert adapted.pattern_decision == "adapt_pattern"
    accepted = AttributeMapping.model_validate(
        {"source_attributes": [], "confidence_score": 0.2, "precedent_decision": "accept_exact_precedent"}
    )
    assert accepted.precedent_decision == "accept_precedent"


def _tbl(name: str, schema: str = "SRC") -> dict:
    return {"database": "DB", "schema": schema, "table": name}


def _household_batch(source_count: int) -> dict:
    """Production shape: target, Source Prep CTEs stamped with the plan prompt, many sources."""
    plan_prompt = "Create a new TMD project and map all targets end to end. " * 12
    payload = _large_envelope(10)
    payload["data"]["attributes"] = [{"target_attribute": c} for c in ("NAME", "FINSERV__LASTREVIEW__C")]
    context = payload["context"]
    context["target_table"] = _tbl("HOUSEHOLD", "TGT")
    cte_sql = "SELECT * FROM DB.SRC.CONTACT_UDFS QUALIFY ROW_NUMBER() OVER (PARTITION BY CONTACT_ID ORDER BY ID) = 1"
    context["semantic_context"] = [
        {"table": _tbl("HOUSEHOLD", "TGT"), "scope": "TABLE", "semantic_model": {
            "description": "Household target",
            "attributes": [{"name": n, "data_type": "TEXT", "summary": f"Target {n}"}
                           for n in ("NAME", "FINSERV__LASTREVIEW__C", "OTHER_TARGET")],
        }},
        *[
            {"table": {"database": "DERIVED", "schema": "DERIVED", "table": f"agent_cte_{i}"}, "scope": "DERIVED_SOURCE",
             "semantic_model": {
                 "description": plan_prompt, "purpose": "Approved plan", "grain": "Target grain",
                 "derived_source_id": f"agent_cte_{i}", "upstream_hash": "u" * 64, "source_dependency_hash": "s" * 64,
                 "sql_text": cte_sql,
                 "output_columns": [{"name": "ID", "data_type": "LongType()", "description": "Id"},
                                    {"name": "FIELD_VALUE", "data_type": "StringType()", "description": "Review date value"}],
             }}
            for i in range(4)
        ],
        *[
            {"table": _tbl(f"SRC_{i}" if i else "CONTACT_UDFS"), "scope": "TABLE", "semantic_model": {
                "description": f"Source {i} " + "d" * 600,
                "domain_summary": "Domain " + "m" * 400,
                "selected_ui_relationships": [_join(j) for j in range(10)],
                "relationships": {"incoming": [{}, {}], "outgoing": [{}]},
                "attributes": [
                    {"name": "ID", "data_type": "NUMBER", "summary": "Unique identifier", "is_primary_key": True,
                     "constraints": ["PRIMARY_KEY", "NOT_NULL"]},
                    {"name": "CONTACT_ID", "data_type": "NUMBER", "summary": "Contact link", "is_foreign_key": True,
                     "constraints": [{"confidence": "MEDIUM", "type": "FOREIGN_KEY",
                                      "references": {"table": "CONTACTS", "column": "ID"}}]},
                    {"name": "FIELD_VALUE", "data_type": "VARCHAR", "summary": "The custom field value as text."},
                ],
            }}
            for i in range(source_count)
        ],
    ]
    context["relation_graph"] = {
        "nodes": [
            *[{"relation_id": f"DB.SRC.{'SRC_' + str(i) if i else 'CONTACT_UDFS'}", "kind": "PHYSICAL_TABLE",
               "alias": f"t{i}_abc123", "table": _tbl(f"SRC_{i}" if i else "CONTACT_UDFS"),
               "output_columns": [{"name": n, "data_type": "TEXT", "is_primary_key": False}
                                  for n in ("ID", "CONTACT_ID", "FIELD_VALUE", *[f"EXTRA_{k}" for k in range(20)])]}
              for i in range(source_count)],
            *[{"relation_id": f"cte_{i}", "kind": "DERIVED_SOURCE", "alias": f"contact_udfs_one_per_contacts_{i}abcde",
               "derived_source_id": f"agent_cte_{i}", "sql_text": cte_sql,
               "output_columns": [{"name": "ID", "data_type": "NUMBER"}, {"name": "FIELD_VALUE", "data_type": "TEXT"}]}
              for i in range(4)],
        ],
        "edges": [],
    }
    return payload


def test_every_source_table_survives_emergency_compaction_with_business_columns() -> None:
    payload = _household_batch(source_count=24)
    payload["context"]["execution_context"]["unbounded_trace"] = "q" * 2000
    result = budget_agent_payload(payload, max_chars=60_000, max_bytes=65_536, emergency=True)

    assert len(result.text) <= 60_000
    semantic = result.payload["context"]["semantic_context"]
    names = [item["table"]["table"] for item in semantic]
    # Target, all 4 CTEs and all 24 sources: no positional cap.
    assert len(names) == 1 + 4 + 24
    assert "CONTACT_UDFS" in names and "SRC_23" in names
    udfs = semantic[names.index("CONTACT_UDFS")]["semantic_model"]
    # Source attributes are not filtered by target-name equality (that removed every business column).
    assert [a["name"] for a in udfs["attributes"]] == ["ID", "CONTACT_ID", "FIELD_VALUE"]
    assert udfs["attributes"][1]["constraints"] == ["FOREIGN_KEY->CONTACTS.ID"]
    assert "selected_ui_relationships" not in result.text
    assert "relationships" not in udfs  # empty incoming/outgoing stubs removed
    # Target model is cut to the batch's columns.
    target = semantic[names.index("HOUSEHOLD")]["semantic_model"]
    assert [a["name"] for a in target["attributes"]] == ["NAME", "FINSERV__LASTREVIEW__C"]
    # CTE bookkeeping and duplicates go: SQL lives in the graph, plan prompt is kept once.
    ctes = [item["semantic_model"] for item in semantic if item["scope"] == "DERIVED_SOURCE"]
    assert all("sql_text" not in cte and "upstream_hash" not in cte for cte in ctes)
    assert "description" in ctes[0] and all("description" not in cte for cte in ctes[1:])
    # Name-echo descriptions ("ID" -> "Id") carry nothing; meaningful ones stay.
    assert ctes[0]["output_columns"] == [{"name": "FIELD_VALUE", "description": "Review date value"}]


def test_graph_keeps_every_column_name_and_drops_types_the_semantic_bundle_has() -> None:
    payload = _household_batch(source_count=24)
    result = budget_agent_payload(payload, max_chars=60_000, max_bytes=65_536, emergency=True)

    nodes = {node["relation_id"]: node for node in result.payload["context"]["relation_graph"]["nodes"]}
    udfs = nodes["DB.SRC.CONTACT_UDFS"]["output_columns"]
    assert [c["name"] for c in udfs] == ["ID", "CONTACT_ID", "FIELD_VALUE", *[f"EXTRA_{k}" for k in range(20)]]
    assert udfs[2] == {"name": "FIELD_VALUE"}  # typed by the semantic entry
    assert udfs[3] == {"name": "EXTRA_0", "data_type": "TEXT"}  # not described elsewhere
    # CTE nodes are the authoritative namespace: names and types stay, SQL stays once.
    assert nodes["cte_0"]["output_columns"] == [{"name": "ID", "data_type": "NUMBER"}, {"name": "FIELD_VALUE", "data_type": "TEXT"}]
    assert nodes["cte_0"]["sql_text"].startswith("SELECT")


def test_tight_stage_shortens_prose_instead_of_dropping_tables() -> None:
    payload = _household_batch(source_count=40)
    result = budget_agent_payload(payload, max_chars=60_000, max_bytes=65_536)

    assert len(result.text) <= 60_000
    semantic = result.payload["context"]["semantic_context"]
    assert len(semantic) == 1 + 4 + 40
    assert all("domain_summary" not in item["semantic_model"] for item in semantic)
    assert all(
        [a["name"] for a in item["semantic_model"]["attributes"]] == ["ID", "CONTACT_ID", "FIELD_VALUE"]
        for item in semantic if item["table"]["table"].startswith(("SRC_", "CONTACT_UDFS"))
    )


def test_column_matched_cte_reference_survives_emergency_re_resolution() -> None:
    from app.core.agent_payload_budget import _prepared_relations, _resolve_pattern

    prepared = _prepared_relations({"relation_graph": {"nodes": [
        {"relation_id": "agent_cte_1", "kind": "DERIVED_SOURCE", "alias": "contact_udfs_one_per_contacts_kjplqu",
         "sql_text": "SELECT CONTACT_ID, FIELD_VALUE, FIELD_NAME FROM UDFS",
         "output_columns": [{"name": n} for n in ("CONTACT_ID", "FIELD_VALUE", "FIELD_NAME")]},
    ]}})
    candidate = {"pattern": {"derived_dependencies": [
        {"name": "ContactUDF", "sql_text": "SELECT CONTACT_ID, FIELD_VALUE, FIELD_NAME FROM UDFS", "output_columns": ["CONTACT_ID", "FIELD_VALUE", "FIELD_NAME"]},
    ]}}
    first = _resolve_pattern(candidate, prepared, emergency=False)
    second = _resolve_pattern(first, prepared, emergency=True)

    assert second["pattern"]["derived_dependencies"] == [{
        "name": "ContactUDF", "prepared_relation_id": "agent_cte_1",
        "prepared_alias": "contact_udfs_one_per_contacts_kjplqu", "matched_by": "sql_and_outputs",
    }]


def test_full_graph_registry_and_catalog_duplicates_fit_without_losing_facts():
    import copy

    payload = _household_batch(source_count=16)
    context = payload["context"]
    nodes = context["relation_graph"]["nodes"]
    for item in context["semantic_context"]:
        model = item["semantic_model"]
        model["semantic_registry"] = {
            "source": "SEM_TABLE_VIEWS", "view_id": item["table"]["table"], "version": 2,
            "status": "ACTIVE", "column_set_hash": "h" * 64, "last_altered_ts": "2026-10-13",
            "physical_view_name": None, "yaml_hash": None, "producer_agent": None,
            "request_id": None, "parent_view_id": None, "change_reason": None,
        }
        node = next((node for node in nodes if node.get("table") == item["table"]), None)
        if node:
            model["column_catalog"] = copy.deepcopy(node["output_columns"])
            for column in model["column_catalog"]:
                column.pop("is_primary_key", None)
                column["semantic_role"] = "business_identifier" if column["name"] == "EXTRA_0" else None
            for attribute in model["attributes"]:
                attribute["business_meaning"] = "This business meaning must remain complete. " * 3
                attribute["summary"] = attribute["business_meaning"]
    context["relation_graph"]["edges"] = [{"edge_id": f"join_{index}", "join_type": "LEFT"} for index in range(15)]
    context["relation_graph"]["value_bindings"] = [{"placeholder": "$FirmID", "resolved_value": "test-firm"}]
    original = copy.deepcopy(payload)
    result = budget_agent_payload(payload, max_chars=60000, max_bytes=65536, emergency=True)
    assert payload == original
    assert len(result.text) <= 60000
    assert len(result.payload["context"]["semantic_context"]) == 21
    graph = result.payload["context"]["relation_graph"]
    assert graph["edges"] == original["context"]["relation_graph"]["edges"]
    assert graph["value_bindings"] == original["context"]["relation_graph"]["value_bindings"]
    source = next(item for item in result.payload["context"]["semantic_context"] if item["table"] == _tbl("CONTACT_UDFS"))
    assert "column_catalog" not in source["semantic_model"]
    assert source["semantic_model"]["attributes"][0]["business_meaning"] == original["context"]["semantic_context"][5]["semantic_model"]["attributes"][0]["business_meaning"]
    assert source["semantic_model"]["semantic_registry"]["view_id"] == "CONTACT_UDFS"
    column = next(column for column in graph["nodes"][0]["output_columns"] if column["name"] == "EXTRA_0")
    assert column["semantic_role"] == "business_identifier"
    assert column.get("data_type", graph["nodes"][0].get("output_column_default_type")) == "TEXT"
    assert graph["nodes"][-1]["sql_text"] == original["context"]["relation_graph"]["nodes"][-1]["sql_text"]


def test_catalog_dedup_keeps_conflicting_and_unrepresented_facts():
    from app.core.agent_payload_budget import _deduplicate_semantic_catalogs

    model = {"attributes": [{"name": "ID", "data_type": "NUMBER"}],
             "column_catalog": [{"name": "ID", "data_type": "TEXT"}, {"name": "ONLY_CATALOG", "data_type": "DATE"}]}
    context = {"semantic_context": [{"table": _tbl("T"), "semantic_model": model}],
               "relation_graph": {"nodes": [{"table": _tbl("T"), "output_columns": [{"name": "ID", "data_type": "NUMBER"}]}]}}
    _deduplicate_semantic_catalogs(context)
    assert model["column_catalog"] == [{"name": "ONLY_CATALOG", "data_type": "DATE"}]
    assert context["relation_graph"]["nodes"][0]["output_columns"][0] == {"name": "ID", "data_type": "NUMBER", "semantic_data_type": "TEXT"}


def test_minimal_recipe_keeps_dependency_and_mode_contract():
    from app.core.agent_payload_budget import _minimal_patterns

    recipe = {"mode": "source", "expression": "TRIM(s.NAME)", "source_dependencies": ["s.NAME"], "null_behavior": "preserve"}
    result = _minimal_patterns({"target_mapping_patterns": [{"pattern": {"target_contract": {"target_column": "NAME"}, "mapping_recipe": recipe}}]}, {"NAME"})
    assert result[0]["pattern"]["mapping_recipe"] == recipe


def test_packed_column_records_round_trip_and_audit_names():
    import copy
    from app.core.agent_payload_budget import _pack_column_records
    from app.core.context_audit import payload_audit

    payload = _household_batch(source_count=16)
    original = copy.deepcopy(payload)
    _pack_column_records(payload["context"])

    def unpack(packed):
        if isinstance(packed, dict):
            return [dict(zip(group["fields"], row)) for group in packed.get("record_groups", [packed]) for row in group["rows"]]
        return packed

    for before, after in zip(original["context"]["relation_graph"]["nodes"], unpack(payload["context"]["relation_graph"]["nodes"])):
        packed = after["output_columns"]
        restored = unpack(packed)
        assert [{key: value for key, value in row.items() if value is not None} for row in restored] == before["output_columns"]
    audit = payload_audit(original, json.dumps(payload))
    assert audit["semantic_item_count"] == 21
    assert audit["semantic_assets"][-1]["attribute_names"] == ["ID", "CONTACT_ID", "FIELD_VALUE"]


def test_repeated_context_dictionary_is_exact_and_auditable():
    import copy
    from app.core.agent_payload_budget import _factor_repeated_context_values
    from app.core.context_audit import payload_audit

    payload = _household_batch(source_count=16)
    original = copy.deepcopy(payload)
    _factor_repeated_context_values(payload)
    assert len(json.dumps(payload)) < len(json.dumps(original))
    dictionary = payload["context_value_dictionary"]

    def expand(value):
        if isinstance(value, dict):
            if set(value) == {"$ctx"}:
                return dictionary[value["$ctx"]]
            return {key: expand(child) for key, child in value.items()}
        if isinstance(value, list):
            return [expand(child) for child in value]
        return value

    assert expand(payload["context"]) == original["context"]
    audit = payload_audit(original, json.dumps(payload))
    assert audit["semantic_item_count"] == 21
    assert audit["semantic_assets"][-1]["attribute_names"] == ["ID", "CONTACT_ID", "FIELD_VALUE"]
