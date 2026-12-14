"""The offline FIR pipeline must keep its streams moving and report when it stops."""

import re
from pathlib import Path

from app.core.config import Settings
from app.core.fir_pipeline_health import fir_pipeline_health

PROCEDURES = Path(__file__).resolve().parents[5] / "infra" / "snowflake" / "fir_system" / "procedures"


def _definition(name: str) -> str:
    return (PROCEDURES / name).read_text(encoding="utf-8")


def _owner_rights_procedures() -> list[Path]:
    return [
        path
        for path in sorted(PROCEDURES.glob("*.sql"))
        if re.search(r"^EXECUTE AS OWNER", path.read_text(encoding="utf-8"), re.MULTILINE)
    ]


def test_owner_rights_procedures_never_create_temporary_tables() -> None:
    # Snowflake rejects temporary tables in owner's-rights procedures; the
    # previous stream consumers failed (or silently skipped) and streams went stale.
    offenders = [
        path.name
        for path in _owner_rights_procedures()
        if re.search(r"CREATE\s+(OR\s+REPLACE\s+)?TEMP(ORARY)?\s+TABLE", path.read_text(encoding="utf-8"), re.I)
    ]
    assert offenders == []


def test_every_stream_read_by_capture_is_drained_in_the_same_transaction() -> None:
    text = _definition("sp-fir-collect-feedback.sql")
    read_streams = set(re.findall(r"FROM __STTM_METADATA_NAMESPACE__\.(STM_FIR_[A-Z_0-9]+)", text))
    drained = set(re.findall(r"\('[a-z_]+', '(STM_FIR_[A-Z_0-9]+)', _collect_", text))

    assert read_streams and read_streams == drained
    assert 'BEGIN TRANSACTION' in text and 'COMMIT' in text
    assert "WHERE 0 = 1" in text


def test_trigger_streams_advance_through_the_drain_sink() -> None:
    for name, stream in (
        ("sp-fir-enrich-context.sql", "STM_FIR_360_CHANGES"),
        ("sp-fir-process-learning-queue.sql", "STM_FIR_LEARNING_WORK_ITEMS"),
    ):
        text = _definition(name)
        assert "TBL_FIR_STREAM_DRAIN" in text, name
        assert f"{stream} WHERE 0 = 1" in text, name


def test_recommendation_decay_starts_from_the_original_confidence() -> None:
    text = _definition("sp-fir-apply-confidence-decay.sql")
    recommendation_update = text.split("TBL_FIR_AGENT_RECOMMENDATIONS\n    SET\n", 1)[1]
    assert recommendation_update.lstrip().startswith("CONFIDENCE = LEAST(1.0,\n            (AGENT_PAYLOAD:initial_confidence::FLOAT")


class _ShowSession:
    def __init__(self, streams: list[dict], tasks: list[dict]) -> None:
        self.streams, self.tasks = streams, tasks
        self.statements: list[str] = []

    def sql(self, statement: str):
        self.statements.append(statement)
        rows = self.streams if "SHOW STREAMS" in statement else self.tasks if "SHOW TASKS" in statement else [{"DEAD_LETTER_COUNT": 0, "EXPIRED_LEASE_COUNT": 0}]
        return type("Q", (), {"collect": lambda _self: [type("R", (), {"as_dict": lambda _r, v=v: v})() for v in rows]})()


def test_pipeline_health_reports_stale_streams_and_suspended_tasks() -> None:
    session = _ShowSession(
        streams=[{"name": "STM_FIR_WORKBENCH_EVENTS", "stale": "true"}, {"name": "STM_FIR_RECOMMENDATIONS", "stale": "false"}],
        tasks=[
            {"name": "TSK_FIR_CAPTURE", "state": "suspended", "last_suspended_reason": "SUSPENDED_DUE_TO_ERRORS"},
            {"name": "TSK_FIR_PROCESS_BATCH", "state": "started"},
        ],
    )

    health = fir_pipeline_health(session, Settings())  # type: ignore[arg-type]

    assert health["healthy"] is False
    assert health["stale_streams"] == ["STM_FIR_WORKBENCH_EVENTS"]
    assert [task["name"] for task in health["suspended_tasks"]] == ["TSK_FIR_CAPTURE"]
    assert all(" IN SCHEMA " in statement for statement in session.statements if statement.startswith("SHOW"))
    assert any("OLDEST_PENDING_SECONDS" in statement for statement in session.statements)
