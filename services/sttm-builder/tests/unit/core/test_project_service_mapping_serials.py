from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

from app.core.project_service import ProjectService
from app.schema.project import STTMRecord


def _row(sttm_id: str, project_id: str, day: int) -> SimpleNamespace:
    data = {"STTM_ID": sttm_id, "PROJECT_ID": project_id, "CREATED_DATETIME": datetime(2026, 12, day)}
    return SimpleNamespace(as_dict=lambda: data)


def _service(rows: list[SimpleNamespace]) -> ProjectService:
    service = ProjectService.__new__(ProjectService)
    service._qualified_name = lambda name: name
    service._settings = SimpleNamespace(snowflake_sttm_table="TBL_STTM")
    service._session = Mock()
    service._session.sql.return_value.collect.return_value = rows
    return service


def test_hidden_mappings_keep_their_place_in_the_numbering():
    # Every row in the table is numbered, including the deleted mapping "b"
    # (the list itself only shows a, c and d).
    service = _service([
        _row("d", "p2", 4),
        _row("b", "p1", 2),  # deleted: hidden from lists, but its row stays
        _row("a", "p1", 1),
        _row("c", "p1", 3),
    ])
    visible = [STTMRecord(sttm_id=i, project_id=p) for i, p in (("a", "p1"), ("c", "p1"), ("d", "p2"))]

    numbered = {r.sttm_id: (r.serial, r.project_serial) for r in service._with_mapping_serials(visible)}

    assert numbered == {"a": (1, 1), "c": (3, 3), "d": (4, 1)}


def test_equal_creation_times_fall_back_to_numeric_id_order():
    service = _service([_row("100", "p", 1), _row("99", "p", 1)])
    overall, _ = service._mapping_serials()
    assert overall == {"99": 1, "100": 2}


def test_empty_list_skips_the_numbering_query():
    service = _service([])
    assert service._with_mapping_serials([]) == []
    service._session.sql.assert_not_called()
