"""Created by / last modified by on mapping (STTM) records."""
from types import SimpleNamespace

from app.core.project_service import ProjectService
from app.schema.project import STTMRecord


def _service() -> ProjectService:
    return ProjectService.__new__(ProjectService)


def _row(**extra):
    return {
        "STTM_ID": 7, "PROJECT_ID": 3, "STTM_NAME": "Map",
        "CREATED_DATETIME": None, "LAST_MODIFIED_DATETIME": None,
        "STTM_METADATA": {"actor_user_id": "ANKURS"},
        **extra,
    }


def test_creator_comes_from_metadata_and_last_writer_from_actor_column():
    record = _service()._sttm_from_row(
        _row(ACTOR_USER_ID="AJITHB", LAST_MODIFIED_BY=None), mapping_counts={})
    assert record.created_by == "ANKURS"
    assert record.updated_by == "AJITHB"


def test_last_writer_falls_back_to_last_modified_by():
    record = _service()._sttm_from_row(_row(LAST_MODIFIED_BY="SMITS"), mapping_counts={})
    assert record.updated_by == "SMITS"


def test_template_creator_display_name_wins_over_actor_id():
    row = _row(STTM_METADATA={"actor_user_id": "42", "created_by_name": "Ankur Sinha"})
    assert _service()._sttm_from_row(row, mapping_counts={}).created_by == "Ankur Sinha"


def test_missing_people_stay_empty():
    record = _service()._sttm_from_row(_row(STTM_METADATA={}), mapping_counts={})
    assert record.created_by is None and record.updated_by is None


def test_user_numbers_are_resolved_to_names_in_one_lookup():
    service = _service()
    service._settings = SimpleNamespace(qualified_users_table="DB.META.USERS")
    service._table_columns = lambda table: {"USER_ID", "DISPLAY_NAME"}
    calls = []

    def sql(statement, params=None):
        calls.append(params)
        return SimpleNamespace(collect=lambda: [
            SimpleNamespace(as_dict=lambda: {"CREATOR_ID": "42", "CREATOR_NAME": "Ankur Sinha"}),
            SimpleNamespace(as_dict=lambda: {"CREATOR_ID": "84", "CREATOR_NAME": "Smit Shah"}),
        ])

    service._session = SimpleNamespace(sql=sql)
    mappings = [
        STTMRecord(sttm_id="a", project_id="p", created_by="42", updated_by="84"),
        STTMRecord(sttm_id="b", project_id="p", created_by="ANKURS", updated_by="ANKURS"),
    ]
    result = service._with_template_creator_names(mappings)
    assert calls == [["42", "84"]]
    assert (result[0].created_by, result[0].updated_by) == ("Ankur Sinha", "Smit Shah")
    assert result[1] is mappings[1]
