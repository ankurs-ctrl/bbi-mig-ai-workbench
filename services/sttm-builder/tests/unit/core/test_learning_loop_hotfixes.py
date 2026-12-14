"""Regression tests for silent learning-loop failures.

Each of these defects was swallowed at runtime (a caught NameError, a
TypeError surfaced as a mock fallback, a SQL filter that hid evidence), so the
tests call the real public entry points instead of the uncached internals.
"""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.core.config import Settings
from app.core.sttm_builder import STTMBuilderService
from app.core.table_selection import TableSelectionService
from app.core.target_mapping_patterns import TargetMappingPatternService
from app.schema.common import TableRef
from app.schema.fir_patterns import TargetMappingPatternV2
from app.schema.sttm_builder import LearningContext, STTMBuilderEnvelopeRequest


def _table(name: str) -> dict:
    return {"database": "DB", "schema": "SCH", "table": name}


def _auto_map_request() -> STTMBuilderEnvelopeRequest:
    return STTMBuilderEnvelopeRequest.model_validate(
        {
            "operation": "sttm.auto_map",
            "context": {
                "project_id": "project-1",
                "sttm_id": "sttm-new",
                "source_tables": [_table("SRC")],
                "target_table": _table("TGT"),
                "selected_columns_by_table": {
                    "DB.SCH.SRC": ["ID", "NAME"],
                    "DB.SCH.TGT": ["CUSTOMER_ID"],
                },
                "workspace_context": {
                    "relationships": [
                        {
                            "left_table": _table("SRC"),
                            "right_table": _table("NOTE"),
                            "conditions": [{"left_column": "ID", "right_column": "SRC_ID"}],
                        }
                    ],
                    "mapping_rows": [
                        {
                            "id": "row-1",
                            "target_column": "CUSTOMER_ID",
                            "source_columns": ["DB.SCH.SRC.ID"],
                            "source_type": "NUMBER",
                        }
                    ],
                },
            },
            "data": {
                "intent": "AUTO_MAP",
                "attributes": [{"target_table": _table("TGT"), "target_attribute": "CUSTOMER_ID"}],
            },
        }
    )


class _RecordingLearningService:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def get_comprehensive_learning_context(self, **kwargs) -> LearningContext:
        self.calls.append(kwargs)
        return LearningContext(retrieval_mode="test")


def test_learning_context_is_attached_to_auto_map_requests() -> None:
    service = STTMBuilderService.__new__(STTMBuilderService)
    learning = _RecordingLearningService()
    service._learning_service = learning

    enriched = service._with_learning_context(_auto_map_request())

    assert enriched.context.learning_context is not None
    assert enriched.meta["learning_context_prepared"] is True
    kwargs = learning.calls[0]
    assert kwargs["target_agent"] == "AGT_SOURCE_MAPPING"
    # Target-table columns are not source evidence; sources are relation-qualified.
    assert kwargs["source_columns"] == ["DB.SCH.SRC.ID", "DB.SCH.SRC.NAME"]
    assert kwargs["source_column_profiles"] == [
        {"physical_name": "DB.SCH.SRC.ID", "type": "NUMBER", "grain": None}
    ]
    assert len(kwargs["relationship_paths"]) == 1
    assert json.loads(kwargs["relationship_paths"][0])["right_table"]["table"] == "NOTE"


def _table_selection_service() -> TableSelectionService:
    settings = MagicMock()
    settings.resolved_semantic_views_table = "REGISTRY.DB.LATEST_TABLES"
    settings.resolved_relationships_procedure = ""
    settings.table_selection_cache_seconds = 3600
    settings.table_selection_stale_if_error_seconds = 86400
    return TableSelectionService(MagicMock(session=MagicMock()), settings)


def test_relationship_listing_goes_through_the_cache_wrapper() -> None:
    service = _table_selection_service()
    loader = MagicMock(return_value=[])
    service._list_relationships_for_tables_uncached = loader  # type: ignore[method-assign]
    # Unique names keep the process-wide cache from leaking across tests.
    tables = [TableRef(database="DB", schema="SCH", table=f"T_{uuid.uuid4().hex}")]

    assert service.list_relationships_for_tables(tables) == []
    assert service.list_relationships_for_tables(tables) == []
    assert loader.call_count == 1


class _CapturingSession:
    def __init__(self, pattern: TargetMappingPatternV2) -> None:
        self.pattern = pattern
        self.statements: list[str] = []

    def sql(self, statement: str):
        self.statements.append(statement)
        rows = []
        if "SELECT PATTERN_PAYLOAD" in statement:
            rows = [
                SimpleNamespace(
                    as_dict=lambda: {
                        "PATTERN_PAYLOAD": json.dumps(self.pattern.model_dump(mode="json"), default=str),
                        "SUPPORT_COUNT": 1,
                        "CONTRADICTION_COUNT": 0,
                        "VALIDATION_STATUS": "published",
                        "CONFIDENCE": 0.97,
                    }
                )
            ]
        return SimpleNamespace(collect=lambda: rows)


def _published_pattern() -> TargetMappingPatternV2:
    return TargetMappingPatternV2(
        pattern_id="pattern_published_elsewhere",
        target_contract={"target_fqn": "DB.SCH.TGT", "target_column": "CUSTOMER_ID", "type": "NUMBER"},
        source_system_profile={"source_tables": ["DB.SCH.SRC"]},
        source_compatibility_signature="signature",
        mapping_recipe={"mode": "direct", "source_dependencies": ["DB.SCH.SRC.ID"]},
        validation_status="published",
        confidence=0.97,
        provenance={"evidence_class": "published_mapping"},
        content_hash="content_hash",
    )


def test_published_patterns_from_other_mappings_are_ranked_not_filtered() -> None:
    session = _CapturingSession(_published_pattern())
    service = TargetMappingPatternService(session, Settings())

    candidates = service.retrieve_candidates(
        target_table="DB.SCH.TGT",
        target_columns=["CUSTOMER_ID"],
        source_tables=["DB.SCH.SRC"],
        workspace_context_id="sttm-new",
        project_id="project-1",
        per_column_limit=3,
    )

    statement = next(item for item in session.statements if "SELECT PATTERN_PAYLOAD" in item)
    assert "STTM_ID IS NULL OR" not in statement
    assert "WHEN STTM_ID = 'sttm-new' THEN 0" in statement
    # Applicability must be evaluated before quotas; twelve incompatible recipes
    # cannot hide a compatible thirteenth recipe from the same target.
    assert "QUALIFY ROW_NUMBER()" not in statement
    assert "ORDER BY EVIDENCE_TIER, SCOPE_RANK" in statement
    assert candidates[0].pattern.pattern_id == "pattern_published_elsewhere"


def test_linked_projects_and_shared_scopes_feed_target_patterns() -> None:
    session = _CapturingSession(_published_pattern())
    service = TargetMappingPatternService(session, Settings())

    service.retrieve_candidates(
        target_table="OTHER_DB.OTHER_SCH.TGT",
        target_columns=["CUSTOMER_ID"],
        source_tables=["DB.SCH.SRC"],
        project_id="p1",
        linked_project_ids=["p2", "p1"],
        logical_target_key="CRM.TGT",
    )

    statement = next(item for item in session.statements if "SELECT PATTERN_PAYLOAD" in item)
    # Shared scopes (client, source_system, target_standard) are visible everywhere;
    # project overrides remain local even when another project is linked.
    assert "(SCOPE <> 'project' OR PROJECT_ID = 'p1')" in statement
    assert "SCOPE <> 'mapping'" in statement
    assert "WHEN PROJECT_ID IN ('p2') THEN 2" in statement
    # A project fixes its own target schema, so the table name and logical key also match.
    assert "UPPER(SPLIT_PART(TARGET_TABLE, '.', -1)) = UPPER('TGT')" in statement
    assert "logical_target_key::STRING) = UPPER('CRM.TGT')" in statement


def test_invalid_pattern_row_is_skipped_not_fatal() -> None:
    good = _published_pattern()
    session = _CapturingSession(good)
    bad_payload = {**good.model_dump(mode="json"), "pattern_id": "bad", "confidence": 7}
    original_sql = session.sql

    def sql(statement: str):
        result = original_sql(statement)
        if "SELECT PATTERN_PAYLOAD" in statement:
            rows = result.collect()
            bad = SimpleNamespace(as_dict=lambda: {"PATTERN_PAYLOAD": json.dumps(bad_payload), "CONFIDENCE": 7})
            return SimpleNamespace(collect=lambda: [bad, *rows])
        return result

    session.sql = sql  # type: ignore[method-assign]
    candidates = TargetMappingPatternService(session, Settings()).retrieve_candidates(
        target_table="DB.SCH.TGT", target_columns=["CUSTOMER_ID"], source_tables=["DB.SCH.SRC"]
    )
    assert [item.pattern.pattern_id for item in candidates] == ["pattern_published_elsewhere"]


def test_source_system_scope_is_a_valid_pattern_scope() -> None:
    payload = {**_published_pattern().model_dump(mode="json"), "scope": "source_system"}
    assert TargetMappingPatternV2.model_validate(payload).scope == "source_system"