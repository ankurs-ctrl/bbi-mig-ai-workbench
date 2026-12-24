from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.exceptions import ConflictError
from app.core.project_service import (
    PUBLISH_MARKER_KEY,
    ProjectService,
    _active_publish_started_at,
    _publish_marker_time,
)


class Row(dict):
    def as_dict(self):
        return dict(self)


def service_with(claim_rows):
    service = ProjectService.__new__(ProjectService)
    statements = []

    def execute(sql, params=None):
        statements.append((sql, params))
        rows = claim_rows if "OBJECT_INSERT" in sql else []
        return SimpleNamespace(collect=lambda: rows)

    service._session = SimpleNamespace(sql=execute)
    service._qualified_name = lambda name: f"DB.S.{name}"
    service._settings = SimpleNamespace(snowflake_sttm_table="STTMS")
    service._table_columns = Mock(return_value={})
    service.ensure_storage_exists = Mock()
    service._publish_sttm = Mock(return_value="published")
    return service, statements


def test_marker_is_active_only_while_fresh():
    now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    fresh = {PUBLISH_MARKER_KEY: {"started_at": _publish_marker_time(now - timedelta(minutes=2))}}
    stale = {PUBLISH_MARKER_KEY: {"started_at": _publish_marker_time(now - timedelta(minutes=16))}}
    assert _active_publish_started_at(fresh, now) == now - timedelta(minutes=2)
    assert _active_publish_started_at(stale, now) is None
    assert _active_publish_started_at({}, now) is None
    assert _active_publish_started_at({PUBLISH_MARKER_KEY: {"started_at": "garbage"}}, now) is None
    assert _active_publish_started_at("not a dict", now) is None


def test_marker_times_sort_as_text():
    early = _publish_marker_time(datetime(2026, 12, 24, 9, 5, 1, tzinfo=timezone.utc))
    late = _publish_marker_time(datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc))
    assert early < late


def test_publish_marks_then_clears_the_mapping():
    service, statements = service_with([Row(number_of_rows_updated=1)])
    assert service.publish_sttm("42", Mock(), user_id="u") == "published"
    sql = [text for text, _ in statements]
    assert "OBJECT_INSERT" in sql[0] and "OBJECT_DELETE" in sql[-1]
    token = statements[0][1][0]
    assert statements[-1][1][1] in token  # the release only removes its own mark


def test_mark_is_cleared_when_publish_fails():
    service, statements = service_with([Row(number_of_rows_updated=1)])
    service._publish_sttm.side_effect = RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        service.publish_sttm("42", Mock(), user_id="u")
    assert "OBJECT_DELETE" in statements[-1][0]


def test_second_publish_is_refused_while_first_runs():
    service, statements = service_with([Row(number_of_rows_updated=0)])
    service.get_sttm_record = Mock(return_value=SimpleNamespace(publish_in_progress=True))
    with pytest.raises(ConflictError, match="already being published") as error:
        service.publish_sttm("42", Mock(), user_id="u")
    assert error.value.status_code == 409
    service._publish_sttm.assert_not_called()
    assert not any("OBJECT_DELETE" in text for text, _ in statements)


def test_publish_goes_ahead_when_mark_cannot_be_saved():
    service, statements = service_with([Row(number_of_rows_updated=0)])
    service.get_sttm_record = Mock(return_value=SimpleNamespace(publish_in_progress=False))
    assert service.publish_sttm("42", Mock(), user_id="u") == "published"
    assert not any("OBJECT_DELETE" in text for text, _ in statements)


def test_mapping_record_reports_publish_in_progress():
    service = ProjectService.__new__(ProjectService)
    started = _publish_marker_time(datetime.now(timezone.utc))
    row = {"STTM_ID": 1, "PROJECT_ID": 2, "STATUS": "COMPLETE",
           "STTM_METADATA": {PUBLISH_MARKER_KEY: {"started_at": started, "token": "t"}}}
    record = service._sttm_from_row(row, mapping_counts={})
    assert record.publish_in_progress is True
    assert record.publish_started_at is not None
    idle = service._sttm_from_row({**row, "STTM_METADATA": {}}, mapping_counts={})
    assert idle.publish_in_progress is False
