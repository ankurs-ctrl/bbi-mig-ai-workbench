"""Created by / last modified by on project records."""
from datetime import datetime
from types import SimpleNamespace

from app.core.project_service import ProjectService
from app.schema.project import ProjectRecord


class _Service(ProjectService):
    _sttm_table = "DB.META.STTM"


def _service() -> ProjectService:
    service = _Service.__new__(_Service)
    service._coerce_json = lambda value, default: value or default
    return service


def _row(**extra):
    return {
        "PROJECT_ID": 3, "PROJECT_NAME": "Proj", "CREATED_BY": "ANKURS",
        "CREATED_DATETIME": datetime(2026, 12, 1, 9, 0),
        "LAST_MODIFIED_DATETIME": datetime(2026, 12, 1, 9, 0),
        **extra,
    }


def test_project_without_mapping_changes_shows_its_creator_as_last_modifier():
    record = _service()._project_from_row(_row(), counts={})
    assert record.created_by == "ANKURS"
    assert record.updated_by == "ANKURS"
    assert record.updated_at == datetime(2026, 12, 1, 9, 0)


def test_newer_mapping_change_becomes_the_project_last_change():
    record = _service()._project_from_row(_row(), counts={
        "LAST_ACTIVITY_AT": datetime(2026, 12, 20, 14, 30), "LAST_ACTIVITY_BY": "AJITHB"})
    assert record.created_by == "ANKURS"
    assert record.created_at == datetime(2026, 12, 1, 9, 0)
    assert record.updated_by == "AJITHB"
    assert record.updated_at == datetime(2026, 12, 20, 14, 30)


def test_older_mapping_change_does_not_replace_a_newer_project_change():
    record = _service()._project_from_row(_row(LAST_MODIFIED_DATETIME=datetime(2026, 12, 22)), counts={
        "LAST_ACTIVITY_AT": datetime(2026, 12, 5), "LAST_ACTIVITY_BY": "AJITHB"})
    assert record.updated_by == "ANKURS"
    assert record.updated_at == datetime(2026, 12, 22)


def test_mapping_change_without_a_person_falls_back_to_the_creator():
    record = _service()._project_from_row(_row(), counts={
        "LAST_ACTIVITY_AT": datetime(2026, 12, 20), "LAST_ACTIVITY_BY": "  "})
    assert record.updated_by == "ANKURS"
    assert record.updated_at == datetime(2026, 12, 20)


def test_last_activity_reads_the_newest_mapping_per_project():
    service = _service()
    service._table_columns = lambda table: {
        "PROJECT_ID", "LAST_MODIFIED_DATETIME", "ACTOR_USER_ID", "LAST_MODIFIED_BY",
        "STTM_METADATA", "RUNTIME_SUPPRESSED", "STATUS"}
    calls = []

    def sql(statement, params=None):
        calls.append((statement, params))
        return SimpleNamespace(collect=lambda: [SimpleNamespace(as_dict=lambda: {
            "PROJECT_ID": "3", "LAST_ACTIVITY_AT": datetime(2026, 12, 20), "LAST_ACTIVITY_BY": "AJITHB"})])

    service._session = SimpleNamespace(sql=sql)
    assert service._project_last_activity("3") == {
        "3": {"LAST_ACTIVITY_AT": datetime(2026, 12, 20), "LAST_ACTIVITY_BY": "AJITHB"}}
    statement, params = calls[0]
    assert params == ["3"]
    assert "QUALIFY ROW_NUMBER()" in statement
    assert "s.ACTOR_USER_ID" in statement and "'DELETED'" in statement


def test_last_activity_failure_keeps_the_list_working():
    service = _service()
    service._table_columns = lambda table: set()

    def sql(statement, params=None):
        raise RuntimeError("no access")

    service._session = SimpleNamespace(sql=sql)
    assert service._project_last_activity() == {}


def test_project_user_numbers_are_resolved_to_names():
    service = _service()
    service._settings = SimpleNamespace(qualified_users_table="DB.META.USERS")
    service._table_columns = lambda table: {"USER_ID", "DISPLAY_NAME"}
    service._session = SimpleNamespace(sql=lambda statement, params=None: SimpleNamespace(collect=lambda: [
        SimpleNamespace(as_dict=lambda: {"CREATOR_ID": "42", "CREATOR_NAME": "Ankur Sinha"})]))
    projects = [
        ProjectRecord(project_id="1", project_name="A", created_by="ANKURS", updated_by="42"),
        ProjectRecord(project_id="2", project_name="B", created_by="ANKURS", updated_by="ANKURS"),
    ]
    result = service._with_project_people_names(projects)
    assert (result[0].created_by, result[0].updated_by) == ("ANKURS", "Ankur Sinha")
    assert result[1] is projects[1]


def test_sign_in_names_are_resolved_to_display_names():
    service = _service()
    service._settings = SimpleNamespace(qualified_users_table="DB.META.USERS")
    service._table_columns = lambda table: {"USER_ID", "SNOWFLAKE_USER", "DISPLAY_NAME"}
    calls = []

    def sql(statement, params=None):
        calls.append((statement, params))
        return SimpleNamespace(collect=lambda: [
            SimpleNamespace(as_dict=lambda: {"CREATOR_ID": "7", "CREATOR_LOGIN": "AJITHB", "CREATOR_NAME": "Ajith Bharathi"}),
            SimpleNamespace(as_dict=lambda: {"CREATOR_ID": "42", "CREATOR_LOGIN": "ANKURS", "CREATOR_NAME": "Ankur Sinha"}),
        ])

    service._session = SimpleNamespace(sql=sql)
    projects = [
        ProjectRecord(project_id="1", project_name="A", created_by="42", updated_by="ajithb"),
        ProjectRecord(project_id="2", project_name="B", created_by="Ankur Sinha", updated_by="UNKNOWN"),
    ]
    result = service._with_project_people_names(projects)
    statement, params = calls[0]
    assert params == ["42", "AJITHB", "UNKNOWN"]
    assert "UPPER(TO_VARCHAR(SNOWFLAKE_USER)) IN" in statement
    assert (result[0].created_by, result[0].updated_by) == ("Ankur Sinha", "Ajith Bharathi")
    # Display names are not looked up, and unknown sign-in names stay as they are.
    assert result[1] is projects[1]
