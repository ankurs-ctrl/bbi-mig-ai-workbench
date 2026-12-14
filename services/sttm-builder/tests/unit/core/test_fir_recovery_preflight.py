from copy import deepcopy
from unittest.mock import MagicMock

import pytest

from scripts.fir_recovery_preflight import CORE_TASKS, build_manifest, reconcile_retained_records
from scripts.bootstrap_sttm_metadata_infra import preflight_fir_activation


def inventory():
    return {"namespace": "DB.META", "task_owner": "OWNER", "effective_execute_task": False,
            "streams": [{"name": "STM_FIR_EVENTS", "stale": True, "table_name": "DB.META.EVENTS"}],
            "tasks": [{"name": name, "owner": "OWNER"} for name in CORE_TASKS]}


def test_task_updates_preserve_identity_and_refuse_unknown_properties():
    from pathlib import Path
    import io
    from snowflake.connector.util_text import split_statements
    from scripts.bootstrap_sttm_metadata_infra import task_update_statements
    path = Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/tasks/fir_tasks.sql"
    count = 0
    for statement, _ in split_statements(io.StringIO(path.read_text(encoding="utf-8")), remove_comments=True):
        if "CREATE OR REPLACE TASK" not in statement:
            assert statement.lstrip().startswith("ALTER TASK"), statement
            continue
        updates = task_update_statements(statement, exists=True)
        if ".TSK_FIR_PROCESS_BATCH " in updates[-1]:
            assert "EXECUTE IMMEDIATE $$" in updates[-1]
            assert "RAISE fir_agent_failed;" in updates[-1]
            assert updates[-1].rstrip(";").endswith("END;\n$$")
        assert all(sql.startswith("ALTER TASK") for sql in updates)
        assert "MODIFY AS" in updates[-1]
        assert task_update_statements(statement, exists=False)[0].startswith("CREATE TASK")
        count += 1
    assert count == 12
    with pytest.raises(ValueError, match="Unsupported task property"):
        task_update_statements("CREATE OR REPLACE TASK DB.S.T\n WAREHOUSE = WH\n AFTER DB.S.P\nAS\nSELECT 1", exists=True)


def test_manifest_is_dry_run_and_expired_history_is_not_claimed_recovered():
    value = inventory()
    before = deepcopy(value)
    result = build_manifest(value)
    assert value == before
    assert result["activation_authorized"] is False
    assert result["grant_for_admin_review"] == "GRANT EXECUTE TASK ON ACCOUNT TO ROLE OWNER;"
    assert "STALE_STREAM_RECONCILIATION_REQUIRED" in result["blockers"]
    assert result["stream_recovery"][0]["expired_history_recoverable"] is False
    value.pop("effective_execute_task")
    assert build_manifest(value)["grant_for_admin_review"] is None


def test_manifest_rejects_identifier_injection():
    value = inventory()
    value["task_owner"] = "OWNER; DROP TABLE X"
    with pytest.raises(ValueError):
        build_manifest(value)


def test_replay_plan_is_bounded_idempotent_and_conflicts_are_quarantined():
    records = [{"idempotency_key": str(index), "payload": {"value": index}} for index in range(12)]
    first = reconcile_retained_records(records + records, set(), limit=10)
    assert len(first["records"]) == 10
    assert first["remaining"] == 2
    checkpoint = {row["idempotency_key"] for row in first["records"]}
    resumed = reconcile_retained_records(records, checkpoint, limit=10)
    assert len(resumed["records"]) == 2
    assert not resumed["apply_allowed"]
    conflict = reconcile_retained_records(records + [{"idempotency_key": "0", "payload": "changed"}], set())
    assert conflict["conflicts"] == ["0"]
    assert "0" not in {row["idempotency_key"] for row in conflict["records"]}


def test_preflight_preserve_suspended_is_read_only_noop():
    connection = MagicMock()
    preflight_fir_activation(connection, "DB.META", "OWNER", {"TSK_FIR_CAPTURE": "suspended"}, "preserve")
    connection.cursor.assert_not_called()


def test_preflight_missing_permission_fails_before_any_mutation():
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.description = [("privilege",), ("granted_on",), ("name",)]
    cursor.fetchall.return_value = []
    with pytest.raises(RuntimeError, match="EXECUTE TASK"):
        preflight_fir_activation(connection, "DB.META", "OWNER", {}, "enable-core")
    assert all(call.args[0].startswith("SHOW ") for call in cursor.execute.call_args_list)


def test_preflight_follows_inherited_privilege_and_blocks_stale_streams():
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    data = {
        "SHOW GRANTS TO ROLE OWNER": ([('privilege',), ('granted_on',), ('name',)], [("USAGE", "ROLE", "CHILD")]),
        "SHOW GRANTS TO ROLE CHILD": ([('privilege',), ('granted_on',), ('name',)], [("EXECUTE TASK", "ACCOUNT", "ACCOUNT")]),
        "SHOW STREAMS LIKE 'STM_FIR%' IN SCHEMA DB.META": ([('name',), ('stale',)], [("STM_FIR_EVENTS", True)]),
    }
    def execute(sql):
        cursor.description, rows = data[sql]
        cursor.fetchall.return_value = rows
    cursor.execute.side_effect = execute
    with pytest.raises(RuntimeError, match="stale streams"):
        preflight_fir_activation(connection, "DB.META", "OWNER", {}, "enable-core")
    assert all(call.args[0].startswith("SHOW ") for call in cursor.execute.call_args_list)


def _scripted_cursor(connection, data):
    cursor = connection.cursor.return_value.__enter__.return_value
    executed = []

    def execute(sql):
        executed.append(sql)
        description, rows = data(sql) if callable(data) else data.get(sql, ([("name",)], []))
        cursor.description = description
        cursor.fetchall.return_value = rows
    cursor.execute.side_effect = execute
    return executed


def test_preflight_allows_stale_signal_streams_that_bootstrap_refreshes():
    connection = MagicMock()
    _scripted_cursor(connection, {
        "SHOW GRANTS TO ROLE OWNER": ([('privilege',), ('granted_on',), ('name',)], [("EXECUTE TASK", "ACCOUNT", "ACCOUNT")]),
        "SHOW STREAMS LIKE 'STM_FIR%' IN SCHEMA DB.META": ([('name',), ('stale',)], [
            ("STM_FIR_360_CHANGES", "true"), ("STM_FIR_WORKBENCH_FEEDBACK", "false")]),
    })
    preflight_fir_activation(connection, "DB.META", "OWNER", {}, "enable-all")


def test_refresh_recreates_only_stale_signal_streams_with_their_contract():
    from scripts.bootstrap_sttm_metadata_infra import refresh_stale_signal_streams
    connection = MagicMock()
    shows = iter([
        [("STM_FIR_CONTEXT_EVIDENCE", "true", "DB.META.TBL_FIR_CONTEXT_EVIDENCE", "Ready o'signal"),
         ("STM_FIR_WORKBENCH_FEEDBACK", "false", "DB.META.TBL_WORKBENCH_FEEDBACK", "")],
        [("STM_FIR_CONTEXT_EVIDENCE", "false", "DB.META.TBL_FIR_CONTEXT_EVIDENCE", "Ready o'signal")],
    ])

    def data(sql):
        if sql.startswith("SHOW STREAMS"):
            return [("name",), ("stale",), ("table_name",), ("comment",)], next(shows)
        if sql.startswith("SHOW TASKS"):
            return [("name",), ("state",)], [("TSK_FIR_CAPTURE", "suspended")]
        return [("status",)], []
    executed = _scripted_cursor(connection, data)
    assert refresh_stale_signal_streams(connection, "DB.META") == ["STM_FIR_CONTEXT_EVIDENCE"]
    created = [sql for sql in executed if sql.startswith("CREATE")]
    assert created == ["CREATE OR REPLACE STREAM DB.META.STM_FIR_CONTEXT_EVIDENCE ON TABLE DB.META.TBL_FIR_CONTEXT_EVIDENCE "
                       "APPEND_ONLY = TRUE SHOW_INITIAL_ROWS = TRUE COMMENT = 'Ready o''signal'"]


@pytest.mark.parametrize("stale,state,match", [
    ("STM_FIR_WORKBENCH_FEEDBACK", "suspended", "reviewed replay"),
    ("STM_FIR_360_CHANGES", "started", "every FIR task suspended"),
])
def test_refresh_fails_closed_for_data_streams_or_running_consumers(stale, state, match):
    from scripts.bootstrap_sttm_metadata_infra import refresh_stale_signal_streams
    connection = MagicMock()

    def data(sql):
        if sql.startswith("SHOW STREAMS"):
            return [("name",), ("stale",), ("table_name",)], [(stale, "true", "DB.META.X")]
        return [("name",), ("state",)], [("TSK_FIR_CAPTURE", state)]
    executed = _scripted_cursor(connection, data)
    with pytest.raises(RuntimeError, match=match):
        refresh_stale_signal_streams(connection, "DB.META")
    assert not any(sql.startswith("CREATE") for sql in executed)


def test_enable_all_policy_resumes_every_installed_fir_task(monkeypatch):
    import scripts.bootstrap_sttm_metadata_infra as bootstrap
    installed = ["TSK_FIR_CAPTURE", "TSK_FIR_STREAM_KEEPALIVE", "TSK_FIR_PROFILE_FEATURES"]
    states = iter([{name: "suspended" for name in installed}, {name: "started" for name in installed}])
    monkeypatch.setattr(bootstrap, "capture_fir_task_states", lambda *_: next(states))
    connection = MagicMock()
    bootstrap.restore_fir_task_states(connection, "DB.META", {}, "enable-all")
    statements = [call.args[0] for call in connection.cursor.return_value.__enter__.return_value.execute.call_args_list]
    assert sorted(statements) == sorted(f"ALTER TASK DB.META.{name} RESUME" for name in installed)


def test_every_fir_task_disables_auto_suspend_and_keepalive_has_no_gate():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/tasks/fir_tasks.sql").read_text(encoding="utf-8")
    tasks = text.split("CREATE OR REPLACE TASK ")[1:]
    assert len(tasks) == 12
    for body in tasks:
        assert "SUSPEND_TASK_AFTER_NUM_FAILURES = 0" in body, body.split()[0]
    keepalive = next(body for body in tasks if body.startswith("__STTM_METADATA_NAMESPACE__.TSK_FIR_STREAM_KEEPALIVE"))
    assert "\nWHEN" not in keepalive and "SP_FIR_STREAM_KEEPALIVE" in keepalive
