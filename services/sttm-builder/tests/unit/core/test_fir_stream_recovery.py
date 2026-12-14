from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from scripts import fir_stream_recovery as recovery


def plan(stream="STM_FIR_WORKBENCH_EVENTS"):
    return recovery.manifest("DB.META", stream, role="OWNER", recovery_id="012345ABCDEF",
                             source_verified=True, consumers_suspended=True)


class Session:
    def __init__(self, value):
        self.plan = value
        self.calls = []
        self.phase = "SPOOLED"
        self.rows = []
        self.conflicts = []
        self.count = 0
        self.fail_merge = False

    def sql(self, sql, params=None):
        self.calls.append((sql, params))
        rows = []
        if "CURRENT_ROLE()" in sql:
            rows = [{"ROLE_NAME": "OWNER"}]
        elif sql.startswith("SHOW TASKS"):
            rows = [{"name": "TSK_FIR_CAPTURE", "state": "suspended"}]
        elif "SELECT MANIFEST_ID, PHASE" in sql:
            rows = [{"MANIFEST_ID": self.plan["manifest_id"], "PHASE": self.phase}]
        elif "COUNT(*) AS CNT" in sql:
            rows = [{"CNT": len(self.rows) if "ROW_KEY=?" in sql else self.count}]
        elif "HAVING" in sql:
            rows = self.conflicts
        elif "SELECT ROW_KEY, ROW_HASH, PAYLOAD" in sql:
            rows = self.rows
        elif sql.startswith("SHOW STREAMS"):
            rows = [{"name": self.plan["stream"], "table_name": "DB.META." + self.plan["source"], "stale": True}]
        elif "MERGE INTO DB.META.TBL_AGENT_FIR_360" in sql and self.fail_merge:
            raise RuntimeError("write failed")
        return SimpleNamespace(collect=lambda: rows)


def test_approval_and_source_allowlist_fail_before_sql():
    value = plan()
    session = Session(value)
    with pytest.raises(PermissionError):
        recovery.prepare(session, value, approval="wrong")
    assert session.calls == []
    changed = {**value, "source": "OTHER"}
    with pytest.raises(PermissionError):
        recovery.prepare(session, changed, approval=value["manifest_id"])
    with pytest.raises(ValueError):
        plan("STM_FIR_UNKNOWN")


def test_initial_capture_created_without_replacing_old_stream():
    value = plan()
    session = Session(value)
    recovery.prepare(session, value, approval=value["manifest_id"])
    sql = "\n".join(text for text, _ in session.calls)
    assert "SHOW_INITIAL_ROWS = TRUE" in sql
    assert "CREATE OR REPLACE" not in sql
    assert "DROP " not in sql
    assert "_ROWS (" in sql


def test_capture_budget_rolls_back_without_consumption():
    value = plan()
    session = Session(value)
    session.count = 11
    with pytest.raises(RuntimeError, match="budget"):
        recovery.capture_overlap(session, value, approval=value["manifest_id"], max_capture_rows=10)
    assert session.calls[-1][0] == "ROLLBACK"
    assert not any(sql.startswith("INSERT") for sql, _ in session.calls)


def test_capture_spools_entire_offset_and_checkpoint_atomically():
    value = plan()
    session = Session(value)
    session.count = 2
    assert recovery.capture_overlap(session, value, approval=value["manifest_id"]) == 2
    statements = [sql for sql, _ in session.calls]
    assert statements[-1] == "COMMIT"
    insertion = next(sql for sql in statements if sql.startswith("INSERT"))
    assert "LIMIT" not in insertion
    assert any("PHASE='SPOOLED'" in sql for sql in statements)


def event():
    return dict(EVENT_ID="e", EVENT_TYPE="sttm.published", USER_ID="u", SESSION_ID=None,
                REQUEST_ID="r", PAGE="mapping", SURFACE="MAPPING", ENTITY_TYPE="sttm",
                ENTITY_IDS=["s"], EVENT_PAYLOAD={"project_id": "p", "sttm_id": "s"},
                CONTEXT_KEY=None, SNAPSHOT_ID="snap", MILESTONE="published", CREATED_AT=None)


def test_real_canonical_collector_and_checkpoint_share_transaction():
    value = plan()
    session = Session(value)
    original = event()
    session.rows = [{"ROW_KEY": "e", "ROW_HASH": "h", "PAYLOAD": deepcopy(original)}]
    assert recovery.replay_batch(session, value, approval=value["manifest_id"])["completed"] == 1
    statements = [sql for sql, _ in session.calls]
    begin = statements.index("BEGIN TRANSACTION")
    merge = next(index for index, sql in enumerate(statements) if "MERGE INTO DB.META.TBL_AGENT_FIR_360" in sql)
    done = next(index for index, sql in enumerate(statements) if "SET DONE=TRUE" in sql)
    assert begin < merge < done < statements.index("COMMIT")
    assert session.rows[0]["PAYLOAD"] == original
    session.fail_merge = True
    with pytest.raises(RuntimeError, match="Canonical collector failed"):
        recovery.replay_batch(session, value, approval=value["manifest_id"])
    assert session.calls[-1][0] == "ROLLBACK"


def test_conflicting_update_or_delete_never_generates_positive_evidence():
    value = plan("STM_FIR_STTM_VERSIONS")
    session = Session(value)
    session.conflicts = [{"ROW_KEY": "asset"}]
    assert recovery.replay_batch(session, value, approval=value["manifest_id"])["status"] == "conflict"
    assert not any("MERGE INTO" in sql for sql, _ in session.calls)


def test_cutover_requires_completed_baseline_and_preserves_old_offset():
    value = plan()
    session = Session(value)
    session.count = 1
    with pytest.raises(RuntimeError, match="incomplete"):
        recovery.cutover(session, value, approval=value["manifest_id"])
    assert not any(sql.startswith("ALTER") for sql, _ in session.calls)
    session.count = 0
    result = recovery.cutover(session, value, approval=value["manifest_id"])
    assert not result["activation_authorized"]
    statements = [sql for sql, _ in session.calls]
    assert any("RENAME TO" in sql and "_OLD_" in sql for sql in statements)
    assert any("AT (STREAM =>" in sql for sql in statements)
    assert not any(" RESUME" in sql or "DROP " in sql or "CREATE OR REPLACE" in sql for sql in statements)


def test_distinct_assets_for_same_target_have_distinct_canonical_keys():
    value = plan("STM_FIR_CLIENT_SQL_ASSETS")
    collector = recovery._collector(value)
    session = Session(value)
    base = dict(PROJECT_ID="p", ENTITY_TYPE="table", ENTITY_IDS=["D.S.T"], TITLE="upload",
                SQL_TEXT="SELECT 1", SQL_KIND="SELECT", DIALECT="snowflake", DESCRIPTION=None,
                SOURCE_LABEL=None, AUTHOR_NAME="u", TAGS=[], ATTRIBUTES={}, STATUS="active", CREATED_AT=None)
    result = {"errors": []}
    collector(session, result, retained_rows=[{**base, "SQL_ASSET_ID": "a"}, {**base, "SQL_ASSET_ID": "b"}])
    assert result["errors"] == []
    keys = [params[0] for sql, params in session.calls if "MERGE INTO DB.META.TBL_AGENT_FIR_360" in sql]
    assert len(keys) == len(set(keys)) == 2


def test_all_declared_fir_streams_have_exact_recovery_contracts():
    from pathlib import Path
    import re
    ddl = (Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/streams/fir_streams.sql").read_text(encoding="utf-8")
    streams = re.findall(r"CREATE STREAM IF NOT EXISTS __STTM_METADATA_NAMESPACE__\.(\w+)\s+ON TABLE __STTM_METADATA_NAMESPACE__\.(\w+)\s+APPEND_ONLY = (TRUE|FALSE)", ddl)
    assert len(streams) == len(recovery.CONTRACTS) == 16
    for name, source, append in streams:
        value = plan(name)
        assert value["source"] == source
        assert value["append_only"] == (append == "TRUE")
        assert callable(recovery._collector(value))


@pytest.mark.parametrize("name", list(recovery.CONTRACTS))
def test_every_stream_supports_prepare_empty_replay_and_cutover(name):
    value = plan(name)
    session = Session(value)
    recovery.prepare(session, value, approval=value["manifest_id"])
    assert recovery.replay_batch(session, value, approval=value["manifest_id"])["completed"] == 0
    recovery.cutover(session, value, approval=value["manifest_id"])
    creates = [sql for sql, _ in session.calls if sql.startswith("CREATE STREAM DB.META.STM_")]
    assert len(creates) == 1
    assert ("SHOW_INITIAL_ROWS = TRUE" in creates[0]) == (value["collector"] == "durable_signal")


def test_cutover_restart_recognizes_pinned_replacement_without_recreating():
    value = plan()
    session = Session(value)
    original_sql = session.sql
    def sql(statement, params=None):
        if statement.startswith("SHOW STREAMS"):
            session.calls.append((statement, params))
            return SimpleNamespace(collect=lambda: [
                {"name": value["stream"] + "_OLD_" + value["recovery_id"], "table_name": "DB.META." + value["source"], "stale": True},
                {"name": value["stream"], "table_name": "DB.META." + value["source"], "stale": False, "comment": "FIR_RECOVERY:" + value["manifest_id"]},
            ])
        return original_sql(statement, params)
    session.sql = sql
    session.phase = "CUTOVER_PENDING"
    assert recovery.cutover(session, value, approval=value["manifest_id"])["status"] == "cutover"
    assert not any(sql.startswith(("CREATE STREAM", "ALTER STREAM")) for sql, _ in session.calls)


def test_retained_mapping_snapshot_is_not_reclassified_as_acceptance():
    value = plan("STM_FIR_STTM_ATTRIBUTES")
    session = Session(value)
    row = dict(ATTRIBUTE_ID="a", STTM_ID="s", ATTRIBUTE_NAME="ID", SOURCE_COLUMN="S.ID",
               TRANSFORMATION_LOGIC="S.ID", DESCRIPTION=None, CALCULATION=None, LAST_MODIFIED_BY="u",
               CREATED_DATETIME=None, LAST_MODIFIED_DATETIME=None, **{"METADATA$ISUPDATE": False})
    result = {"errors": []}
    recovery._collector(value)(session, result, retained_rows=[row])
    assert result["errors"] == []
    merge = next(params for sql, params in session.calls if "MERGE INTO" in sql)
    assert "mapping.snapshot_observed" in merge
    assert "mapping.accept" not in merge


def test_cutover_before_first_capture_is_blocked():
    value = plan()
    session = Session(value)
    session.phase = "CAPTURING"
    with pytest.raises(RuntimeError, match="checkpoint"):
        recovery.cutover(session, value, approval=value["manifest_id"])
