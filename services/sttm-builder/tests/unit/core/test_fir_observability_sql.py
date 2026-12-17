from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[5]
FIR_ROOT = REPO_ROOT / "infra" / "snowflake" / "fir_system"


def _read(relative_path: str) -> str:
    return (REPO_ROOT / relative_path).read_text(encoding="utf-8").upper()


def test_run_observability_schema_covers_cost_scope_and_quality_metrics() -> None:
    ddl = _read("infra/snowflake/fir_system/tables/fir_v2_schema.sql")

    required_columns = {
        "TRIGGER_REASON",
        "ASSET_COUNT",
        "TARGET_ROW_COUNT",
        "DUPLICATE_WORK_SKIPPED",
        "PATTERNS_EXTRACTED",
        "PATTERNS_ENRICHED",
        "PATTERNS_REJECTED",
        "PATTERNS_PROMOTED",
        "AGENT_REQUEST_COUNT",
        "INPUT_TOKENS",
        "OUTPUT_TOKENS",
        "TOOL_CALL_COUNT",
        "DURATION_MS",
        "RETRY_COUNT",
        "CIRCUIT_BREAKER_STATUS",
        "ESTIMATED_COST",
        "QUERY_TAG",
        "RESULT_VALIDATION_STATUS",
    }

    assert "TBL_FIR_RUN_OBSERVABILITY" in ddl
    assert required_columns.issubset(set(ddl.split()))
    assert "VW_FIR_RUN_OPERATIONS" in ddl


def test_operational_alert_view_covers_required_failure_modes() -> None:
    ddl = _read("infra/snowflake/fir_system/tables/fir_v2_schema.sql")

    for alert_type in (
        "IDLE_AGENT_CALL",
        "DUPLICATE_ASSET_PROCESSING",
        "DAILY_BUDGET_THRESHOLD",
        "STUCK_WORK",
        "REPEATED_TIMEOUT",
    ):
        assert f"'{alert_type}'" in ddl

    assert "0.8 *" in ddl
    assert "DATEADD('HOUR', -24" in ddl


def test_agent_and_promotion_stages_emit_run_telemetry() -> None:
    agent = _read(
        "infra/snowflake/fir_system/procedures/sp-fir-run-agent-native.sql"
    )
    queue = _read(
        "infra/snowflake/fir_system/procedures/"
        "sp-fir-process-learning-queue.sql"
    )
    grants = _read("infra/snowflake/fir_system/grants/fir_grants.sql")

    assert "INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OBSERVABILITY" in agent
    assert "INPUT_TOKENS" in agent and "OUTPUT_TOKENS" in agent
    assert "PATTERNS_PROMOTED" in queue
    assert "PATTERNS_PROMOTED = NULL" in queue
    assert "RESULT_VALIDATION_STATUS = 'SEARCH_VISIBILITY_UNVERIFIED'" in queue
    assert "RESULT:OBSERVABILITY_RUN_ID::STRING" in queue
    assert "METRICS.GET('PATTERNS_ENRICHED') OR TARGET_ROW_COUNT" not in agent
    assert "TBL_FIR_RUN_OBSERVABILITY" in grants
    assert "VW_FIR_RUN_OPERATIONS" in grants
    assert "VW_FIR_OPERATIONAL_ALERTS" in grants


def test_agent_reconciles_stale_budget_reservations_before_invocation() -> None:
    agent = _read(
        "infra/snowflake/fir_system/procedures/sp-fir-run-agent-native.sql"
    )

    bridge = _read('infra/snowflake/fir_system/procedures/sp-fir-invoke-agent.sql')
    assert 'SP_FIR_RUN_AGENT_NATIVE(:TASK_PAYLOAD)' in bridge
    assert "SET STATUS = 'ABANDONED'" in agent
    assert 'EXPIRES_AT <= CURRENT_TIMESTAMP()' in agent
    assert agent.index("SET STATUS = 'ABANDONED'") < agent.index('INTO :V_COUNT_REQUESTS')


def test_upload_learning_escalates_only_non_routine_patterns() -> None:
    service = _read(
        "services/sttm-builder/app/core/target_mapping_patterns.py"
    )

    assert "ROUTINE_ENRICHMENT_COMPLETE" in service
    assert "AGENT_INVOKED" in service
    assert "CONTRADICTION_COUNT" in service
    assert "RELATIONSHIP_DEPENDENCIES" in service
    assert "DERIVED_DEPENDENCIES" in service
    assert service.index("WHEN 'PATTERN_CONFLICT_ANALYSIS' THEN 2") < service.index(
        "WHEN 'AGENT_SEMANTIC_ENRICHMENT' THEN 3"
    )


def test_semantic_change_streams_use_raw_metadata_registry_tables() -> None:
    streams = _read("infra/snowflake/fir_system/streams/fir_streams.sql")

    assert "__SEMANTIC_REGISTRY_NAMESPACE__" not in streams
    assert (
        "ON TABLE __STTM_METADATA_NAMESPACE__.SEM_TABLE_VIEWS"
        in streams
    )
    assert (
        "ON TABLE __STTM_METADATA_NAMESPACE__.SEM_COLUMN_VIEWS"
        in streams
    )
    assert "VW_FIR_STREAM_HEALTH" in streams
    assert "HAS_PENDING_DATA" in streams
    assert "INFORMATION_SCHEMA.STREAMS" not in streams
    assert "ACCOUNT_USAGE.STREAMS" not in streams
    assert "NULL::BOOLEAN AS STALE" in streams
    assert "NULL::TIMESTAMP_LTZ AS STALE_AFTER" in streams
    assert "NULL::NUMBER AS HOURS_UNTIL_STALE" in streams
    assert "FROM PENDING;" in streams
    assert "USE SHOW STREAMS IN SCHEMA" in streams
    assert "DROP STREAM IF EXISTS __STTM_METADATA_NAMESPACE__.STM_FIR_INFERENCES" in streams

def test_both_fir_workers_and_scheduled_batch_use_the_native_runner() -> None:
    sql = _read("infra/snowflake/fir_system/procedures/sp-fir-run-agent-native.sql")
    tasks = _read("infra/snowflake/fir_system/tasks/fir_tasks.sql")
    app = _read("services/sttm-builder/app/core/target_mapping_patterns.py")
    queue = _read("infra/snowflake/fir_system/procedures/sp-fir-process-learning-queue.sql")
    deploy = _read("infra/snowflake/scripts/deploy-fir-system.sh")
    assert "LANGUAGE SQL" in sql and "DATA_AGENT_RUN" in sql and "PACKAGES" not in sql
    assert 'SP-FIR-RUN-AGENT-NATIVE.SQL' in deploy
    assert 'SP-FIR-INVOKE-AGENT.SQL' in deploy  # upgrades installed legacy callers
    for runtime in (app, tasks, queue):
        assert "SP_FIR_RUN_AGENT_NATIVE" in runtime
        assert "SP_FIR_INVOKE_AGENT" not in runtime
    assert '"LEARNING_JOB_ID": JOB_ID' in app and '"LEARNING_JOB_ID": JOB_ID' in queue
    assert "TBL_AGENT_FIR_360" in sql and "TBL_FIR_CONTEXT_EVIDENCE" in sql
    assert sql.index("UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_ADMISSION") < sql.index("V_COUNT_REQUESTS, :V_COUNT_TOKENS, :V_ACTIVE")
    assert sql.index("COMMIT;") < sql.index("SELECT TRY_PARSE_JSON(SNOWFLAKE.CORTEX.DATA_AGENT_RUN")
    assert "OBSERVABILITY_RUN_ID" in sql and "V_RESPONSE:WARNINGS" in sql
    assert "TOOL:STATUS::VARCHAR" in sql
    assert "PAYLOAD:STATUS::VARCHAR" in sql
    assert "RETURNED_VALUE:STATUS::VARCHAR" in sql
    assert "'REJECTED', 'DENIED'" in sql
    assert sql.index("IF (ARRAY_SIZE(V_FAILED_TOOLS) > 0)") < sql.index("V_STATUS := 'SUCCESS'")
