from app.core.mapping_knowledge_projector import MappingKnowledgeProjector


class _Recorder:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def record_learning(self, **kwargs):
        self.items.append(kwargs)
        return f"learning_{len(self.items)}"


def test_projector_captures_structural_mapping_shape() -> None:
    recorder = _Recorder()
    projector = MappingKnowledgeProjector(recorder)

    count = projector.project(
        project_id="project_1",
        sttm_id="mapping_1",
        user_id="user_1",
        outcome="published",
        snapshot={
            "provenance": "historical_import",
            "source_tables": [
                {"database": "RAW", "schema": "CRM", "table": "CONTACT"},
                {"database": "RAW", "schema": "CRM", "table": "ADDRESS"},
            ],
            "target_table": {
                "database": "CURATED",
                "schema": "CRM",
                "table": "CONTACT_DIM",
            },
            "mapping_rows": [
                {
                    "target_column": "CONTACT_ID",
                    "source_columns": ["RAW.CRM.CONTACT.ID"],
                },
                {
                    "target_column": "SOURCE_SYSTEM",
                    "constant_value": "CRM",
                },
                {
                    "target_column": "FULL_NAME",
                    "source_columns": ["RAW.CRM.CONTACT.FIRST_NAME", "RAW.CRM.CONTACT.LAST_NAME"],
                    "expression": "CONCAT(FIRST_NAME, ' ', LAST_NAME)",
                },
            ],
            "relationships": [
                {
                    "left_table": "RAW.CRM.CONTACT",
                    "right_table": "RAW.CRM.ADDRESS",
                    "join_type": "LEFT",
                    "condition": "CONTACT.ID = ADDRESS.CONTACT_ID",
                    "cardinality": "one_to_many",
                }
            ],
            "filters": [{"expression": "CONTACT.IS_ACTIVE = TRUE"}],
            "grouping": ["CONTACT.ID"],
            "sorting": [{"column": "CONTACT.UPDATED_AT", "direction": "DESC"}],
            "ctes": [
                {
                    "name": "latest_address",
                    "input_tables": ["RAW.CRM.ADDRESS"],
                    "grain": "one row per contact",
                    "purpose": "Select the latest address",
                }
            ],
            "validation": {"status": "passed"},
        },
    )

    assert count == len(recorder.items) == 10
    learning_types = [item["learning_type"] for item in recorder.items]
    assert learning_types.count("column_mapping") == 3
    assert "transformation_pattern" in learning_types
    assert "table_relationship" in learning_types
    assert "query_filter" in learning_types
    assert "query_grouping" in learning_types
    assert "query_sorting" in learning_types
    assert "cte_lineage" in learning_types
    assert "validation_outcome" in learning_types

    constant = next(
        item
        for item in recorder.items
        if item["learning_type"] == "column_mapping"
        and item["attributes"]["target_column"] == "SOURCE_SYSTEM"
    )
    assert constant["attributes"]["reusability"] == "project_specific"
    assert constant["attributes"]["constant_value"] == "CRM"
    assert constant["confidence"] == 1.0


def test_workspace_cte_metadata_survives_published_learning():
    recorder = _Recorder()
    source = {"id": "final", "name": "final", "sql_text": "SELECT ID FROM base",
              "definition_sql": "SELECT ID FROM base", "parent_derived_source_ids": ["base-id"],
              "keys": ["ID"], "base_source_tables": [{"database": "D", "schema": "S", "table": "A"}],
              "source_dependency_hash": "revision-2", "semantic_quality": "declared",
              "business_description": "One eligible account", "grain": "account",
              "column_semantics": [{"name": "ID", "business_meaning": "Legacy account key",
                                    "null_behavior": "Never null"}]}
    MappingKnowledgeProjector(recorder).project(
        project_id="p", sttm_id="m", user_id="u", outcome="published",
        snapshot={"derived_sources": [source]}, strict=True,
    )
    evidence = next(item["attributes"] for item in recorder.items if item["learning_type"] == "cte_lineage")
    assert evidence["parent_ids"] == ["base-id"]
    assert evidence["key_columns"] == ["ID"]
    assert evidence["input_tables"] == source["base_source_tables"]
    for key in ("source_dependency_hash", "semantic_quality", "business_description", "grain", "column_semantics"):
        assert evidence[key] == source[key]


def test_published_projector_preserves_durable_evidence_and_skips_unresolved_rows():
    recorder = _Recorder()
    evidence = {"contract_version": "mapping_evidence_v1", "stage": "published", "project_id": "p",
                "sttm_id": "m", "snapshot_id": "snap", "event_id": "publish:m:1", "version_id": "1"}
    MappingKnowledgeProjector(recorder).project(project_id="p", sttm_id="m", user_id="u", outcome="published",
        snapshot={"mapping_rows": [{"target_column": "ID", "source_columns": ["a.ID"], "status": "MAPPED"},
                                   {"target_column": "MISSING", "status": "UNMAPPED"}]}, evidence=evidence)
    assert len(recorder.items) == 1
    assert recorder.items[0]["attributes"]["trust_stage"] == "published"
    assert recorder.items[0]["attributes"]["learning_evidence"] == evidence


def test_row_save_does_not_promote_unrelated_relationships():
    recorder = _Recorder()
    MappingKnowledgeProjector(recorder).project(project_id="p", sttm_id="m", user_id="u", outcome="accepted",
        snapshot={"mapping_rows": [{"target_column": "ID", "source_columns": ["a.ID"], "status": "MAPPED"}],
                  "relationships": [{"left_table": "a", "right_table": "b", "condition": "a.ID=b.ID"}]},
        rows_only=True)
    assert [item["learning_type"] for item in recorder.items] == ["column_mapping"]


def test_assistant_apply_preserves_origin_without_manufacturing_acceptance():
    recorder = _Recorder()
    origin = {"kind": "assistant_apply", "requestId": "agent-request", "artifactType": "transformation_rules"}
    MappingKnowledgeProjector(recorder).project(project_id="p", sttm_id="m", user_id="u", outcome="workspace.autosaved",
        snapshot={"mapping_rows": [{"target_column": "NAME", "source_columns": ["a.NAME"], "status": "MAPPED",
                                    "expression": "TRIM(a.NAME)", "learning_origin": origin}]}, rows_only=True)
    assert len(recorder.items) == 2
    for item in recorder.items:
        assert item["attributes"]["decision_stage"] == "applied_draft"
        assert item["attributes"]["trust_stage"] == "observation"
        assert item["attributes"]["learning_origin"] == origin
