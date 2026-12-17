"""Exercise the real embedded Python handler without calling Snowflake."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def handler():
    path = Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/procedures/sp-fir-process-learning-queue.sql"
    source = path.read_text(encoding="utf-8").split("$$", 2)[1]
    namespace = {}
    exec(compile(source, str(path), "exec"), namespace)
    return namespace


def query(rows):
    return SimpleNamespace(collect=lambda: rows)


def test_missing_and_dead_letter_dependencies_block_agent(handler):
    rows = [
        {"WORK_ITEM_TYPE": "document_parse", "ITEM_COUNT": 1, "INCOMPLETE_DEPENDENCIES": 0},
        {"WORK_ITEM_TYPE": "semantic_enrichment", "ITEM_COUNT": 2, "INCOMPLETE_DEPENDENCIES": 1},
        {"WORK_ITEM_TYPE": "pattern_conflict_analysis", "ITEM_COUNT": 1, "INCOMPLETE_DEPENDENCIES": 0},
    ]
    session = SimpleNamespace(sql=lambda *args, **kwargs: query(rows))
    ready = handler["_dependencies_complete"]
    assert not ready(session, "job", "agent_semantic_enrichment", 2)
    rows[1]["INCOMPLETE_DEPENDENCIES"] = 0
    assert ready(session, "job", "agent_semantic_enrichment", 2)
    assert not ready(session, "job", "agent_semantic_enrichment", 3)
    rows.pop()
    assert not ready(session, "job", "agent_semantic_enrichment", 2)


def test_missing_or_running_agent_is_not_already_complete(handler):
    session = Mock()
    session.sql.side_effect = [query([]), query([{"CNT": 0}])]
    assert handler["_run_agent"](session, "job", "asset") == "waiting_for_agent"
    session.call.assert_not_called()


def test_agent_claim_loser_does_not_invoke_model(handler):
    session = Mock()
    session.sql.side_effect = [query([{"WORK_ITEM_ID": "item", "ATTEMPT_COUNT": 0}]),
                               query([{"number_of_rows_updated": 0}])]
    assert handler["_run_agent"](session, "job", "asset") == "waiting_for_agent"
    session.call.assert_not_called()
    claim = session.sql.call_args.args[0]
    assert "LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()" in claim
    assert "snowflake_catchup:" in claim


def test_enrichment_transaction_rolls_back_on_required_write_failure(handler):
    statements = []
    def execute(sql, **kwargs):
        statements.append(sql)
        if "SET PATTERN_PAYLOAD" in sql:
            raise RuntimeError("storage unavailable")
        return query([])
    with pytest.raises(RuntimeError, match="storage unavailable"):
        handler["_complete_deterministic_enrichment"](SimpleNamespace(sql=execute), "job", 10)
    assert statements[0] == "BEGIN TRANSACTION"
    assert statements[-1] == "ROLLBACK"
    assert "COMMIT" not in statements


def test_alternative_recipes_do_not_trigger_global_contradiction_writes(handler):
    session = Mock()
    session.sql.return_value = query([])
    handler["_complete_conflict_stage"](session, "job")
    sql = session.sql.call_args.args[0]
    assert "explicit_negative_evidence_only" in sql
    assert "TBL_FIR_TARGET_MAPPING_PATTERNS" not in sql
    assert session.sql.call_args.kwargs["params"] == ["job"]


def test_refresh_never_shrinks_expected_inventory_or_reports_dead_letters_complete(handler):
    session = Mock()
    session.sql.side_effect = [query([{"DISCOVERED": 1, "COMPLETED": 1, "FAILED": 0,
                                      "REMAINING": 0, "DEAD_LETTER": 0, "TOTAL_ITEMS": 6}]), query([])]
    result = handler["_refresh_job"](session, "job", 2)
    assert result["status"] == "failed"
    assert result["discovered"] == 2
    sql = session.sql.call_args.args[0]
    assert "incomplete_work_inventory" in sql
    assert "DISCOVERED_PATTERN_COUNT =" not in sql


@pytest.mark.parametrize("response", [
    {"status": "no_work"}, {"status": "success", "agent_invoked": False},
    {"status": "success", "agent_invoked": True, "errors": ["write failed"]},
])
def test_no_work_or_http_success_cannot_complete_required_agent_work(handler, response):
    session = Mock()
    session.sql.side_effect = [query([{"WORK_ITEM_ID": "item", "ATTEMPT_COUNT": 0}]),
                               query([{"number_of_rows_updated": 1}]),
                               query([{"PATTERN_COUNT": 3, "ESCALATION_COUNT": 1}]),
                               query([{"DISCOVERED_PATTERN_COUNT": 3}]),
                               query([{"CNT": 3}]), query([])]
    session.call.return_value = response
    assert handler["_run_agent"](session, "job", "asset") == "retry"
    assert "SET STATUS = 'completed'" not in session.sql.call_args.args[0]


def test_routine_catchup_skips_model_only_after_canonical_pattern_check(handler):
    session = Mock()
    session.sql.side_effect = [query([{"WORK_ITEM_ID": "item", "ATTEMPT_COUNT": 0}]),
                               query([{"number_of_rows_updated": 1}]),
                               query([{"PATTERN_COUNT": 1, "ESCALATION_COUNT": 0}]),
                               query([{"DISCOVERED_PATTERN_COUNT": 1}]),
                               query([{"number_of_rows_updated": 1}])]
    assert handler["_run_agent"](session, "job", "asset") == "routine_enrichment_complete"
    session.call.assert_not_called()
    assert "LEASE_EXPIRES_AT > CURRENT_TIMESTAMP()" in session.sql.call_args.args[0]


def test_incomplete_canonical_inventory_cannot_skip_agent(handler):
    session = Mock()
    session.sql.side_effect = [query([{"WORK_ITEM_ID": "item", "ATTEMPT_COUNT": 0}]),
                               query([{"number_of_rows_updated": 1}]),
                               query([{"PATTERN_COUNT": 1, "ESCALATION_COUNT": 0}]),
                               query([{"DISCOVERED_PATTERN_COUNT": 2}]), query([])]
    assert handler["_run_agent"](session, "job", "asset") == "retry"
    session.call.assert_not_called()
    assert "SET STATUS = 'pending'" in session.sql.call_args.args[0]


def test_post_processing_counts_persisted_rows_not_inventory_and_never_claims_index_visibility(handler):
    session = Mock()
    session.sql.side_effect = [query([]), query([{"CNT": 1}]), query([]), query([])]
    handler["_complete_post_agent_stages"](session, "job")
    telemetry = session.sql.call_args_list[2].args[0]
    assert "COUNT(DISTINCT p.PATTERN_ID)" in telemetry
    assert "i.STATUS = 'completed'" in telemetry
    assert "p.PATTERN_PAYLOAD:validation_status::STRING = p.VALIDATION_STATUS" in telemetry
    assert "RESULT:observability_run_id::STRING" in telemetry
    assert "PATTERNS_PROMOTED = NULL" in telemetry
    assert "search_visibility_unverified" in telemetry
    stage = session.sql.call_args.args[0]
    assert "'search_visibility_verified', FALSE" in stage


@pytest.mark.parametrize("job_status,expected", [
    ("failed", "failed"), ("running", "in_progress"), ("completed", "completed"), (None, "no_work"),
])
def test_queue_reports_actual_job_outcome_and_polls_durable_backlog(handler, job_status, expected):
    handler["_consume_ready_stream"] = Mock()
    handler["_dependencies_complete"] = Mock(return_value=False)
    handler["_refresh_job"] = Mock(return_value={"status": job_status})
    session = Mock()
    jobs = [{"LEARNING_JOB_ID": "job", "ASSET_ID": "asset", "DISCOVERED_PATTERN_COUNT": 2}] if job_status else []
    session.sql.return_value = query(jobs)
    result = handler["process_queue"](session)
    assert result["status"] == expected
    assert result["search_visibility_verified"] is False
    # The ready-signal stream is advanced every run so it cannot go stale.
    handler["_consume_ready_stream"].assert_called_once_with(session)
    assert result["trigger_stream_consumed"] is True
    selection = session.sql.call_args_list[0].args[0]
    assert "SYSTEM$STREAM_HAS_DATA" not in selection
    assert "ORDER BY j.UPDATED_AT, j.CREATED_AT" in selection


@pytest.mark.parametrize("failure", ["stale stream", "stream does not exist"])
def test_queue_does_not_touch_optional_stream_before_durable_jobs(handler, failure):
    def execute(sql, **kwargs):
        if "STM_FIR_LEARNING_WORK_ITEMS" in sql:
            raise RuntimeError(failure)
        return query([{"LEARNING_JOB_ID": "new-publication", "ASSET_ID": "asset", "DISCOVERED_PATTERN_COUNT": 1}])
    handler["_dependencies_complete"] = Mock(return_value=False)
    handler["_refresh_job"] = Mock(return_value={"status": "running"})
    result = handler["process_queue"](SimpleNamespace(sql=execute))
    handler["_refresh_job"].assert_called_once()
    assert result["trigger_stream_consumed"] is False
    assert result["status"] == "in_progress"


def test_queue_database_errors_are_not_hidden_as_no_work(handler):
    session = Mock()
    session.sql.side_effect = RuntimeError("queue access denied")
    with pytest.raises(RuntimeError, match="queue access denied"):
        handler["process_queue"](session)


def test_application_worker_never_marks_requested_inventory_as_promoted():
    from app.core.config import Settings
    from app.core.target_mapping_patterns import TargetMappingPatternService
    session = Mock()
    service = TargetMappingPatternService(session, Settings())
    result = service._process_work_item("search_index_promotion", {"asset_id": "asset", "pattern_count": 507})
    assert result == {"asset_id": "asset", "status": "ready_for_search_refresh", "search_visibility_verified": False}
    session.sql.assert_not_called()


def test_scheduled_queue_polls_backlog_after_stream_drains_without_changing_cadence():
    path = Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/tasks/fir_tasks.sql"
    sql = path.read_text(encoding="utf-8").split("CREATE OR REPLACE TASK __STTM_METADATA_NAMESPACE__.TSK_FIR_LEARNING_QUEUE", 1)[1].split(";", 1)[0]
    assert "SCHEDULE = 'USING CRON 40 2,14 * * * UTC'" in sql
    assert "SYSTEM$STREAM_HAS_DATA" not in sql
    assert "SP_FIR_PROCESS_LEARNING_QUEUE(1, 10)" in sql

def test_package_prerequisite_dead_letters_without_transient_retry(handler):
    session = Mock()
    session.sql.side_effect = [query([{"WORK_ITEM_ID": "item", "ATTEMPT_COUNT": 0}]),
                               query([{"number_of_rows_updated": 1}]),
                               query([{"PATTERN_COUNT": 1, "ESCALATION_COUNT": 1}]),
                               query([{"DISCOVERED_PATTERN_COUNT": 1}]),
                               query([{"CNT": 1}]), query([])]
    session.call.return_value = {"status": "failed", "errors": ["Anaconda shared repository validation requires SFDB"]}
    assert handler["_run_agent"](session, "job", "asset") == "dead_letter"
    update = session.sql.call_args.args[0]
    assert "fir_agent_package_unavailable" in update and "SET STATUS = 'dead_letter'" in update


def test_profile_aggregates_all_columns_after_capping_sample():
    path = Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/procedures/sp-fir-refresh-features.sql"
    namespace = {}
    exec(compile(path.read_text(encoding="utf-8").split("$$", 2)[1], str(path), "exec"), namespace)
    session = Mock()
    session.sql.side_effect = [
        query([{"FQN": "D.S.T", "DATABASE_NAME": "D", "SCHEMA_NAME": "S", "TABLE_NAME": "T", "ROW_COUNT": 10,
                "COLUMN_SET_HASH": "hash", "SEMANTIC_VIEW": {}}]),
        query([]),
        query([{"COLUMN_NAME": name, "DATA_TYPE": "TEXT", "ATTRIBUTE_VIEW": {}} for name in ["A", 'B"C']]),
        query([{"ROW_COUNT": 10, "NULL_COUNT_0": 0, "DISTINCT_COUNT_0": 3, "NULL_COUNT_1": 2, "DISTINCT_COUNT_1": 4}]),
        query([]),
    ]
    assert namespace["refresh_features"](session, "profile")["refreshed_count"] == 1
    assert session.sql.call_count == 5
    aggregation = session.sql.call_args_list[3].args[0]
    assert 'COUNT_IF("B""C" IS NULL)' in aggregation
    assert 'LIMIT 100000' in aggregation and ') AS PROFILE_SAMPLE' in aggregation
