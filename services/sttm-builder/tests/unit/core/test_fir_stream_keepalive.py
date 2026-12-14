"""Exercise the real embedded keepalive handler without calling Snowflake."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/procedures/sp-fir-stream-keepalive.sql"


@pytest.fixture
def handler():
    source = PATH.read_text(encoding="utf-8").split("$$", 2)[1]
    namespace = {}
    exec(compile(source, str(PATH), "exec"), namespace)
    return namespace


class Session:
    def __init__(self, streams, tasks, has_data=()):
        self.streams, self.tasks, self.has_data = streams, tasks, set(has_data)
        self.statements = []

    def sql(self, statement, params=None):
        self.statements.append((statement, params))
        if statement.startswith("SHOW STREAMS"):
            rows = self.streams
        elif statement.startswith("SHOW TASKS"):
            rows = self.tasks
        elif "SYSTEM$STREAM_HAS_DATA" in statement:
            rows = [{"HAS_DATA": any(name in statement for name in self.has_data)}]
        else:
            rows = []
        return type("Q", (), {"collect": lambda _self: [type("R", (), {"as_dict": lambda _r, v=v: v, "__getitem__": lambda _r, k, v=v: v[k]})() for v in rows]})()


def stream(name, days, stale="false"):
    return {"name": name, "stale": stale, "stale_after": datetime.now(timezone.utc) + timedelta(days=days)}


def test_empty_streams_are_refreshed_and_near_stale_streams_are_consumed(handler):
    names = [*handler["SIGNAL_STREAMS"], *handler["CAPTURE_STREAMS"]]
    streams = [stream(name, 10) for name in names]
    streams[0] = stream("STM_FIR_LEARNING_WORK_ITEMS", 1)
    streams[-1] = stream("STM_FIR_CLIENT_SQL_ASSETS", 1)
    session = Session(streams, [{"name": "TSK_FIR_CAPTURE", "state": "started"}],
                      has_data={"STM_FIR_LEARNING_WORK_ITEMS", "STM_FIR_CLIENT_SQL_ASSETS"})
    report = handler["keepalive"](session, 4)
    assert report["drained"] == ["STM_FIR_LEARNING_WORK_ITEMS"]
    assert report["capture_triggered"] is True
    assert len(report["refreshed"]) == len(names) - 2
    sql = [statement for statement, _ in session.statements]
    assert any("FROM __STTM_METADATA_NAMESPACE__.STM_FIR_LEARNING_WORK_ITEMS WHERE 0 = 1" in s for s in sql)
    # Data-carrying changes are never discarded; their collector consumes them.
    assert not any("STM_FIR_CLIENT_SQL_ASSETS WHERE 0 = 1" in s for s in sql)
    assert "EXECUTE TASK __STTM_METADATA_NAMESPACE__.TSK_FIR_CAPTURE" in sql
    assert report["healthy"] is True
    assert sql[-1].startswith("INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_STREAM_HEALTH_LOG")


def test_stale_missing_and_suspended_are_reported_unhealthy_without_mutation(handler):
    streams = [stream("STM_FIR_360_CHANGES", -1, stale="true")]
    session = Session(streams, [{"name": "TSK_FIR_CAPTURE", "state": "suspended"}])
    report = handler["keepalive"](session, 4)
    assert report["stale"] == ["STM_FIR_360_CHANGES"]
    assert "STM_FIR_WORKBENCH_FEEDBACK" in report["missing"]
    assert report["suspended_tasks"] == ["TSK_FIR_CAPTURE"]
    assert report["healthy"] is False and report["capture_triggered"] is False
    assert not any("WHERE 0 = 1" in s or s.startswith("EXECUTE") for s, _ in session.statements)
