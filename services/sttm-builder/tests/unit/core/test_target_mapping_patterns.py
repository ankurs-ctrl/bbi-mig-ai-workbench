from __future__ import annotations

from types import SimpleNamespace
import pytest

from app.core.target_mapping_patterns import (
    TargetMappingPatternService,
    _vendor_family_from_sources,
)


class _Settings:
    snowflake_target_mapping_patterns_table = "PATTERNS"
    snowflake_fir_learning_jobs_table = "JOBS"
    snowflake_fir_learning_work_items_table = "ITEMS"

    @staticmethod
    def qualify_table_name(name: str) -> str:
        return name


def _service() -> TargetMappingPatternService:
    return TargetMappingPatternService(SimpleNamespace(), _Settings())  # type: ignore[arg-type]


def test_extracts_one_pattern_per_target_and_preserves_placeholders() -> None:
    patterns = _service().extract_document_patterns(
        asset_id="asset-1",
        project_id="project-1",
        evidence_class="validated_mapping",
        base_confidence=0.9,
        parsed_document={
            "target_table": "TARGET.ACCOUNT",
            "source_tables": ["REDTAIL.CONTACTS"],
            "source_system": "REDTAIL",
            "column_mappings": [
                {
                    "target_alias": "PARENTID",
                    "transformation": "$ParentOfficeID",
                },
                {
                    "target_alias": "LEGACY_ID__C",
                    "source_columns": ["REDTAIL.CONTACTS.LEGACY_HH_ID"],
                    "transformation": "CONCAT('HH-', LEGACY_HH_ID)",
                },
            ],
        },
    )

    assert len(patterns) == 2
    assert patterns[0].mapping_recipe["mode"] == "value"
    assert patterns[0].mapping_recipe["placeholder"] == "$ParentOfficeID"
    assert patterns[0].scope == "client"
    assert patterns[1].mapping_recipe["mode"] == "complex"
    assert patterns[1].target_contract["semantic_role"] == "LEGACY"


def test_project_literal_is_not_promoted_as_client_wide_learning() -> None:
    pattern = _service().extract_document_patterns(
        asset_id="asset-2",
        project_id="project-2",
        evidence_class="unvalidated_authored_mapping_workbook",
        base_confidence=0.68,
        parsed_document={
            "target_table": "TARGET.ACCOUNT",
            "column_mappings": [
                {
                    "target_alias": "OWNERID",
                    "constant_value": "'005-project-specific'",
                }
            ],
        },
    )[0]

    assert pattern.scope == "project"
    assert pattern.mapping_recipe["expression"] is None
    assert pattern.mapping_recipe["has_project_specific_literal"] is True
    assert "Do not reuse" in pattern.exclusions[0]


def test_vendor_compatibility_requires_both_current_and_historical_vendor() -> None:
    assert _vendor_family_from_sources(["DB.REDTAIL.CONTACTS"]) == "REDTAIL"
    assert _vendor_family_from_sources(["DB.UNRECOGNIZED.CONTACTS"]) is None


def test_saved_mapping_type_fields_are_preserved_without_inventing_source_grain():
    patterns = _service().extract_document_patterns(asset_id="saved", project_id="p",
        evidence_class="published_mapping", base_confidence=.9, parsed_document={
            "target_table": "D.S.T", "column_mappings": [
                {"target_column": "NAME", "source_columns": ["a.NAME"], "source_type": "TEXT", "target_type": "VARCHAR"},
                {"target_column": "DISPLAY", "source_columns": ["a.NAME", "a.ID"], "source_type": "TEXT", "target_type": "VARCHAR"},
            ]})
    assert patterns[0].target_contract["type"] == "VARCHAR"
    assert patterns[0].mapping_recipe["target_type"] == "VARCHAR"
    assert patterns[0].source_system_profile["source_columns"][0]["type"] == "TEXT"
    assert patterns[0].source_system_profile["source_columns"][0]["grain"] is None
    assert all(item["type"] is None for item in patterns[1].source_system_profile["source_columns"])


def test_saved_population_dictionary_survives_recipe_projection(monkeypatch):
    from unittest.mock import Mock
    from app.core.config import Settings
    from app.core.project_service import ProjectService
    captured = []
    monkeypatch.setattr(TargetMappingPatternService, "upsert_patterns", lambda self, patterns: captured.extend(patterns) or len(patterns))
    service = ProjectService.__new__(ProjectService)
    service._session = Mock()
    service._settings = Settings(FIR_TARGET_MAPPING_PATTERNS_V2=True, FIR_DURABLE_JOBS_V2=False)
    service._project_business_context = lambda _: {}
    filters = {"filter_sql": "a.IS_ACTIVE = TRUE", "group_by_sql": "a.NAME",
               "query_modifiers": {"qualify": "ROW_NUMBER() OVER (ORDER BY a.NAME)=1"}}
    service._record_target_mapping_patterns(project_id="p", sttm_id="m", snapshot={
        "target_table": {"database": "D", "schema": "S", "table": "T"}, "source_tables": [],
        "mapping_rows": [{"target_column": "NAME", "target_type": "VARCHAR", "source_columns": ["a.NAME"], "status": "MAPPED"}],
        "filters": filters}, evidence_class="validated_mapping", validation_status="validated", base_confidence=.9, strict=True)
    assert len(captured) == 1
    assert captured[0].query_shaping_dependencies == [{"rule_type": "saved_population", "population_contract": filters}]
    assert captured[0].target_contract["type"] == "VARCHAR"


def test_published_row_contracts_survive_capture_and_support_compatible_reuse(monkeypatch):
    import hashlib
    from unittest.mock import Mock
    from app.core.config import Settings
    from app.core.project_service import ProjectService
    captured = []
    monkeypatch.setattr(TargetMappingPatternService, "upsert_patterns", lambda self, patterns: captured.extend(patterns) or len(patterns))
    service = ProjectService.__new__(ProjectService)
    service._session = Mock()
    service._settings = Settings(FIR_TARGET_MAPPING_PATTERNS_V2=True, FIR_DURABLE_JOBS_V2=False)
    service._project_business_context = Mock(side_effect=AssertionError("must not read mutable project context"))
    sql = "SELECT TRIM(a.NAME), $FirmID FROM D.S.A a"
    snapshot = {
        "snapshot_id": "published-snapshot", "_publication_capture": {"id": "capture"},
        "raw_mapping_sql": sql, "project_description": "Captured project purpose",
        "source_system_key": "HUBSPOT", "logical_target_table_key": "CRM.HOUSEHOLD",
        "target_table": {"database": "D", "schema": "S", "table": "T"},
        "source_tables": [{"database": "D", "schema": "S", "table": "A"}],
        "relation_graph": {"nodes": [{"alias": "a", "table": {"database": "D", "schema": "S", "table": "A"},
            "grain": "One customer", "output_columns": [{"name": "NAME", "data_type": "TEXT"}]}]},
        "mapping_rows": [
            {"target_column": "NAME", "status": "MAPPED", "source_columns": ["D.S.A.NAME"], "target_type": "VARCHAR", "expression": "TRIM(a.NAME)"},
            {"target_column": "FIRM", "status": "MAPPED", "mapping_mode": "attribute", "attribute_name": "FirmID", "target_type": "VARCHAR"},
        ],
    }
    assert service._record_target_mapping_patterns(project_id="old-project", sttm_id="published", snapshot=snapshot,
        evidence_class="published_mapping", validation_status="published", base_confidence=.97,
        strict=True, publication_version_id="7") == 2
    pattern = captured[0]
    assert pattern.source_system_profile["project_context"]["project_description"] == "Captured project purpose"
    assert pattern.source_system_profile["vendor_family"] == "HUBSPOT"
    assert pattern.target_contract["logical_target_key"] == "CRM.HOUSEHOLD"
    assert pattern.source_system_profile["source_columns"][0]["grain"] == "One customer"
    assert pattern.source_system_profile["source_columns"][0]["type"] == "TEXT"
    assert pattern.provenance["publication_version_id"] == "7"
    assert pattern.provenance["snapshot_id"] == "published-snapshot"
    assert pattern.provenance["sql_artifact_hashes"]["raw_mapping_sql"] == hashlib.sha256(sql.encode()).hexdigest()
    assert captured[1].mapping_recipe["placeholder"] == "$FirmID"
    assert all(item.validation_status == "published" for item in captured)
    session = Mock()
    session.sql.return_value.collect.return_value = [SimpleNamespace(as_dict=lambda: {
        "PATTERN_ID": pattern.pattern_id, "TARGET_COLUMN": "NAME", "VALIDATION_STATUS": "published",
        "PATTERN_PAYLOAD": pattern.model_dump(mode="json"), "CONFIDENCE": .97})]
    reader = TargetMappingPatternService(session, Settings())
    args = dict(target_table="D.S.T", target_columns=["NAME"], source_tables=["D.S.A"],
        source_columns=["D.S.A.NAME"], project_id="new-project", discovered_only=True,
        additional_pattern_ids=[pattern.pattern_id])
    accepted = reader.retrieve_candidates(**args, source_column_profiles=[{
        "physical_name": "D.S.A.NAME", "type": "TEXT", "grain": "One customer"}])[0]
    assert accepted.decision == "accept_exact_precedent"
    incompatible = reader.retrieve_candidates(**args, source_column_profiles=[{
        "physical_name": "D.S.A.NAME", "type": "TEXT", "grain": "One transaction"}])[0]
    assert incompatible.decision == "unresolved"


def test_publication_projection_does_not_silently_skip_unextractable_mapped_rows(monkeypatch):
    import pytest
    from unittest.mock import Mock
    from app.core.config import Settings
    from app.core.project_service import ProjectService
    persist = Mock()
    monkeypatch.setattr(TargetMappingPatternService, "upsert_patterns", persist)
    service = ProjectService.__new__(ProjectService)
    service._session = Mock()
    service._settings = Settings(FIR_TARGET_MAPPING_PATTERNS_V2=True, FIR_DURABLE_JOBS_V2=False)
    service._project_business_context = Mock(side_effect=AssertionError("must not read later project state"))
    with pytest.raises(ValueError, match="every mapped row"):
        service._record_target_mapping_patterns(project_id="p", sttm_id="m", snapshot={
            "target_table": {"database": "D", "schema": "S", "table": "T"},
            "mapping_rows": [{"target_column": "NAME", "status": "MAPPED"}],
        }, evidence_class="published_mapping", validation_status="published", base_confidence=.97, strict=True)
    persist.assert_not_called()


def test_nested_semantic_profiles_keep_quoted_names_and_conflicts_unknown():
    from app.core.mapping_contracts import semantic_column_profiles
    profiles = semantic_column_profiles("a", {
        "output_columns": [{"name": '"Name"', "data_type": "TEXT"}, {"name": "NAME", "data_type": "NUMBER"}],
        "column_semantics": [{"name": '"Name"', "data_type": "DATE"}],
    })
    assert len(profiles) == 2
    assert profiles[0]["type"] is None
    assert profiles[1]["type"] == "NUMBER"


def test_wide_target_paging_does_not_starve_last_columns_or_required_evidence():
    service = _service()
    calls = []
    def retrieve_page(**kwargs):
        calls.append(kwargs)
        return [SimpleNamespace(pattern=SimpleNamespace(pattern_id=f"{column}:{index}"))
                for column in kwargs["target_columns"] for index in range(5)]
    service.retrieve_candidates = retrieve_page
    columns = [f"COL_{index}" for index in range(281)]
    result = TargetMappingPatternService.retrieve_candidates(service,
        target_table="DB.T.WIDE", target_columns=columns, source_tables=["DB.S.A"],
        project_id="p1", limit=240, per_column_limit=4, additional_pattern_ids=["mandatory"])
    assert len(calls) == 6
    assert [column for call in calls for column in call["target_columns"]] == columns
    assert all(call["limit"] >= len(call["target_columns"]) * 4 for call in calls)
    assert all(call["project_id"] == "p1" and call["additional_pattern_ids"] == ["mandatory"] for call in calls)
    assert result[-1].pattern.pattern_id == "COL_280:4"
    assert len(result) == 281 * 5


def test_discovered_only_hydration_never_expands_to_unsearched_patterns():
    from unittest.mock import Mock
    from app.core.config import Settings
    session = SimpleNamespace(sql=Mock(return_value=SimpleNamespace(collect=lambda: [])))
    service = TargetMappingPatternService(session, Settings())
    args = dict(target_table="D.S.T", target_columns=["NAME"], source_tables=["D.S.A"], project_id="p", discovered_only=True)
    assert service.retrieve_candidates(**args, additional_pattern_ids=[]) == []
    session.sql.assert_not_called()
    assert service.retrieve_candidates(**args, additional_pattern_ids=["id'1", "id2"]) == []
    query = session.sql.call_args.args[0]
    assert "PATTERN_ID IN (?,?)" in query
    assert "id'1" not in query
    assert session.sql.call_args.kwargs["params"] == ["id'1", "id2"]


def test_discovered_ids_cannot_bypass_opt_in_positive_quota():
    from unittest.mock import Mock
    from app.core.config import Settings
    patterns = _service().extract_document_patterns(asset_id="asset", project_id="p",
        evidence_class="validated_mapping", base_confidence=.9,
        parsed_document={"target_table": "D.S.T", "source_tables": ["D.S.A"],
                         "column_mappings": [{"target_alias": "NAME", "source_columns": ["D.S.A.X"],
                                              "transformation": f"CONCAT(X, '{index}')"} for index in range(10)]})
    rows = [SimpleNamespace(as_dict=lambda pattern=pattern: {"PATTERN_PAYLOAD": pattern.model_dump(mode="json"),
            "VALIDATION_STATUS": "published", "CONFIDENCE": .9}) for pattern in patterns]
    session = SimpleNamespace(sql=Mock(return_value=SimpleNamespace(collect=lambda: rows)))
    service = TargetMappingPatternService(session, Settings())
    args = dict(target_table="D.S.T", target_columns=["NAME"], source_tables=["D.S.A"], project_id="p",
                additional_pattern_ids=[pattern.pattern_id for pattern in patterns], limit=1, per_column_limit=1)
    assert len(service.retrieve_candidates(**args)) == 10
    assert len(service.retrieve_candidates(**args, hard_positive_limit=True)) == 1


def test_admission_reports_invalid_filtered_and_unresolved_records_without_promoting():
    from unittest.mock import Mock
    from app.core.config import Settings
    pattern = _service().extract_document_patterns(asset_id="asset", project_id="p",
        evidence_class="published_mapping", base_confidence=.9,
        parsed_document={"target_table": "D.S.T", "source_tables": ["D.S.A"],
                         "column_mappings": [{"target_alias": "NAME", "source_columns": ["D.S.A.X"]}]})[0]
    payload = pattern.model_dump(mode="json")
    invalid = {**payload, "pattern_id": "malformed", "created_at": "bad timestamp"}
    records = [
        {"PATTERN_ID": "malformed", "TARGET_COLUMN": "NAME", "PATTERN_PAYLOAD": invalid, "VALIDATION_STATUS": "published"},
        {"PATTERN_ID": pattern.pattern_id, "TARGET_COLUMN": "NAME", "PATTERN_PAYLOAD": payload, "VALIDATION_STATUS": "published"},
    ]
    session = Mock()
    session.sql.return_value.collect.return_value = [SimpleNamespace(as_dict=lambda record=record: record) for record in records]
    diagnostics = {}
    candidates = TargetMappingPatternService(session, Settings()).retrieve_candidates(
        target_table="D.S.T", target_columns=["NAME"], source_tables=["D.S.A"], discovered_only=True,
        additional_pattern_ids=[pattern.pattern_id, "malformed", "filtered"], diagnostics=diagnostics)
    assert len(candidates) == 1 and candidates[0].decision == "unresolved"
    failures = {item["pattern_id"]: item for item in diagnostics["exclusions"]}
    assert failures["malformed"]["reason"] == "invalid_pattern_contract"
    assert failures["malformed"]["fields"][0]["path"] == "created_at"
    assert failures["filtered"]["reason"] == "not_returned_by_canonical_filters"
    assert "compatible_source_grain" in failures[pattern.pattern_id]["missing_dependencies"]


def test_fir_stage_waits_for_all_predecessors_not_clock_order():
    service = _service()
    calls = []
    remaining = [1]
    stages = ["document_parse", "semantic_enrichment", "pattern_conflict_analysis",
              "agent_semantic_enrichment", "recommendation_generation"]
    def execute(sql, params=None):
        calls.append((sql, params))
        records = [{"WORK_ITEM_TYPE": stage, "ITEM_COUNT": 2 if stage == "semantic_enrichment" else 1,
                    "INCOMPLETE_DEPENDENCIES": remaining[0] if stage == "semantic_enrichment" else 0}
                   for stage in stages]
        return SimpleNamespace(collect=lambda: [SimpleNamespace(as_dict=lambda row=row: row) for row in records])
    service._session = SimpleNamespace(sql=execute)
    assert not service._work_dependencies_complete("job", "search_index_promotion", expected_pattern_count=2)
    assert "COALESCE(STATUS, '') <> 'completed'" in calls[-1][0]
    assert calls[-1][1] == ["job", "document_parse", "semantic_enrichment",
        "pattern_conflict_analysis", "agent_semantic_enrichment", "recommendation_generation"]
    remaining[0] = 0
    assert service._work_dependencies_complete("job", "search_index_promotion", expected_pattern_count=2)
    assert not service._work_dependencies_complete("job", "search_index_promotion", expected_pattern_count=3)
    stages.remove("agent_semantic_enrichment")
    assert not service._work_dependencies_complete("job", "search_index_promotion", expected_pattern_count=2)


def test_zero_pattern_job_does_not_require_nonexistent_semantic_items():
    service = _service()
    service._session = SimpleNamespace(sql=lambda *args, **kwargs: SimpleNamespace(collect=lambda: [
        SimpleNamespace(as_dict=lambda: {"WORK_ITEM_TYPE": "document_parse", "ITEM_COUNT": 1,
                                        "INCOMPLETE_DEPENDENCIES": 0})]))
    assert service._work_dependencies_complete("job", "pattern_conflict_analysis", expected_pattern_count=0)
    assert not service._work_dependencies_complete("job", "pattern_conflict_analysis", expected_pattern_count=1)


def test_distinct_recipes_do_not_become_global_contradictions():
    service = _service()
    calls = []
    def execute(sql, params=None):
        calls.append((sql, params))
        return SimpleNamespace(collect=lambda: [])
    service._session = SimpleNamespace(sql=execute)
    result = service._process_work_item("pattern_conflict_analysis", {"asset_id": "asset"})
    assert result["policy"] == "explicit_negative_evidence_only"
    assert calls[0][0].strip().startswith("SELECT")
    assert calls[0][1] == ["asset"]
    assert "UPDATE" not in calls[0][0]


def test_fir_unknown_dependency_visibility_is_not_success():
    import pytest
    service = _service()
    service._session = SimpleNamespace(sql=lambda *args, **kwargs: SimpleNamespace(collect=lambda: []))
    with pytest.raises(RuntimeError, match="could not be verified"):
        service._work_dependencies_complete("job", "recommendation_generation", expected_pattern_count=1)


def test_application_worker_cannot_process_a_lost_claim():
    from unittest.mock import Mock
    from app.core.config import Settings
    from app.schema.fir_patterns import FIRLearningJobResponse
    service = TargetMappingPatternService(Mock(), Settings())
    service.get_job = Mock(return_value=FIRLearningJobResponse(learning_job_id="job", status="running"))
    service._work_dependencies_complete = Mock(return_value=True)
    service._process_work_item = Mock()
    service._refresh_job = Mock(return_value=service.get_job.return_value)
    item = SimpleNamespace(as_dict=lambda: {"WORK_ITEM_ID": "item", "WORK_ITEM_TYPE": "document_parse",
                                          "PAYLOAD": {}, "ATTEMPT_COUNT": 0})
    service._session.sql.side_effect = [SimpleNamespace(collect=lambda: [item]),
                                       SimpleNamespace(collect=lambda: [{"number_of_rows_updated": 0}])]
    service.process_learning_job("job", worker_id="worker")
    service._process_work_item.assert_not_called()


def test_published_pattern_status_survives_deterministic_enrichment():
    import json
    service = _service()
    statements = []
    def execute(sql, **kwargs):
        statements.append(sql)
        row = SimpleNamespace(as_dict=lambda: {"PATTERN_PAYLOAD": json.dumps({"validation_status": "published"}),
                                              "VALIDATION_STATUS": "published"})
        return SimpleNamespace(collect=lambda: [row] if "SELECT PATTERN_PAYLOAD" in sql else [])
    service._session = SimpleNamespace(sql=execute)
    service._process_work_item("semantic_enrichment", {"pattern_id": "pattern"})
    assert '"validation_status": "published"' in statements[-1]

def test_dead_letter_job_reports_stage_failure_without_claiming_overall_readiness():
    native = "SQL compilation error: Snowflake database is not installed for this account. Anaconda shared repository validation requires SFDB. private details"
    stages = ['document_parse', 'semantic_enrichment', 'pattern_conflict_analysis', 'agent_semantic_enrichment',
              'recommendation_generation', 'search_index_promotion']
    items = [dict(WORK_ITEM_TYPE=stage, STATUS=status, ERROR={'message': native} if status == 'dead_letter' else None)
             for stage, status in zip(stages, ['completed', 'completed', 'completed', 'dead_letter', 'pending', 'pending'])]
    class Row(dict):
        def as_dict(self):
            return self
    result_sets = iter([[Row(LEARNING_JOB_ID='job', STATUS='failed', DISCOVERED_PATTERN_COUNT=1,
                            COMPLETED_PATTERN_COUNT=1, FAILED_PATTERN_COUNT=0)], [Row(item) for item in items]])
    service = _service()
    service._session = SimpleNamespace(sql=lambda *args: SimpleNamespace(collect=lambda: next(result_sets)))
    job = service.get_job('job')
    assert job.status == job.readiness == 'failed'
    assert job.pattern_progress == 1 and job.progress == 0.5
    assert job.failed_pattern_count == 0 and job.failed_work_item_count == 1
    assert job.failures[0].code == 'fir_agent_package_unavailable'
    assert job.failures[0].stage == 'agent_semantic_enrichment'
    assert job.failures[0].retryable is False
    assert 'private details' not in job.model_dump_json()

def test_search_readiness_requires_the_persisted_recommendation_id_in_the_index():
    service = _service()
    service._settings = SimpleNamespace(qualify_metadata_object_name=lambda name: name)
    seen = []
    def execute(sql, params=None):
        seen.append((sql, params))
        if 'SEARCH_PREVIEW' in sql:
            assert params is None and 'KNOWLEDGE_ID' in sql and 'project' in sql
            return SimpleNamespace(collect=lambda **_: [{'RESULT': {'results': hits}}])
        assert params[:3] == ['job', 'project', 'asset']
        assert 'TBL_FIR_RUN_OUTCOMES' in sql and 'TBL_FIR_RUN_EVIDENCE' in sql
        assert 'LEAST(invocation.EXPIRES_AT,invocation.COMPLETED_AT)' in sql
        return SimpleNamespace(collect=lambda **_: [{'KNOWLEDGE_ID': 'recommendation', 'SEARCH_TEXT': 'scope text', 'OUTCOME_KIND': 'new_recommendation'}])
    service._session = SimpleNamespace(sql=execute)
    hits = [{'KNOWLEDGE_ID': 'other'}]
    assert service._learning_output_status('asset', 'project', [], run_id=None) == (None, 'unverified')
    assert service._learning_output_status('asset', 'project', [], run_id='firrun_current', job_id='job') == (1, 'pending')
    hits.append({'KNOWLEDGE_ID': 'recommendation'})
    assert service._learning_output_status('asset', 'project', [], run_id='firrun_current', job_id='job') == (1, 'verified')
    assert len(seen) == 4

def test_scoped_agent_enrichment_uses_native_runner_and_preserves_receipt():
    from unittest.mock import Mock

    class Row(dict):
        def as_dict(self):
            return self

    service = _service()
    service._settings = SimpleNamespace(
        fir_agent_processing_enabled=True,
        fir_agent_max_patterns_per_batch=10,
        fir_agent_daily_request_limit=50,
        fir_agent_daily_token_limit=20_000_000,
        fir_agent_max_concurrency=2,
        snowflake_target_mapping_patterns_table='PATTERNS',
        snowflake_fir_learning_work_items_table='ITEMS',
        qualify_table_name=lambda name: name,
        qualify_metadata_object_name=lambda name: f'DB.SCHEMA.{name}',
    )
    session = Mock()
    session.sql.return_value.collect.return_value = [Row(PATTERN_COUNT=1, ESCALATION_COUNT=1)]
    session.call.return_value = {'status': 'success', 'agent_invoked': True, 'errors': [], 'observability_run_id': 'firrun_1', 'persisted_agent_outcomes_verified': True,
                                 'scope_complete': True, 'total_evidence_count': 1,
                                 'verified_evidence_count': 1, 'remaining_evidence_count': 0}
    service._session = session
    result = service._process_work_item('agent_semantic_enrichment',
                                        {'learning_job_id': 'job', 'asset_id': 'asset', 'pattern_count': 1})
    name, payload = session.call.call_args.args
    assert name == 'DB.SCHEMA.SP_FIR_RUN_AGENT_NATIVE'
    assert payload['learning_job_id'] == 'job'
    assert payload['processing_options']['priority_asset_id'] == 'asset'
    assert result['observability_run_id'] == 'firrun_1'
    assert result['persisted_agent_outcomes_verified'] is True
    session.call.return_value['persisted_agent_outcomes_verified'] = False
    with pytest.raises(RuntimeError, match='enrichment failed'):
        service._process_work_item('agent_semantic_enrichment', {'learning_job_id': 'job', 'asset_id': 'asset', 'pattern_count': 1})
