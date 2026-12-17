import inspect
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.auth.models import AppPersona, CurrentPrincipal
from app.auth.persona.permissions import get_permissions
from app.core.custom_rule_service import (
    CustomRuleService,
    custom_rule_sql_hash,
)
from app.core.exceptions import AppValidationError, CustomRuleNameConflictError, NotFoundError
from app.schema.project import ProjectCustomRuleSaveRequest


class _Row:
    def __init__(self, values):
        self._values = values

    def as_dict(self):
        return self._values


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def collect(self):
        return self._rows


class _Session:
    def __init__(self, rows, project_exists=True):
        self.rows = rows
        self.project_exists = project_exists
        self.calls = []

    def sql(self, query, params=None):
        self.calls.append(query)
        upper = query.upper()
        if "INSERT INTO" in upper:
            return _Query([])
        if "TBL_PROJECT_CUSTOM_RULES" in query and "SELECT" in upper:
            return _Query([_Row(row) for row in self.rows])
        if "TBL_PROJECTS" in query:
            return _Query([_Row({"PROJECT_ID": "1"})] if self.project_exists else [])
        return _Query([])


def _service(rows, project_exists=True):
    service = CustomRuleService.__new__(CustomRuleService)
    service._session = _Session(rows, project_exists=project_exists)
    service._settings = SimpleNamespace(
        snowflake_project_custom_rules_table="DB.META.TBL_PROJECT_CUSTOM_RULES",
        snowflake_projects_table="DB.META.TBL_PROJECTS",
        qualify_metadata_object_name=lambda value: value,
    )
    service.ensure_table_exists = lambda: None
    return service


def _payload(name="Standardize Name", expression="UPPER(a.NAME)"):
    return ProjectCustomRuleSaveRequest(rule_name=name, expression=expression, origin_sttm_id="sttm-1")


def _stored(expression="UPPER(a.NAME)", name="Standardize Name", version=1, is_latest=True):
    return {
        "RULE_ID": "rule-1",
        "PROJECT_ID": "1",
        "RULE_NAME": name,
        "DESCRIPTION": None,
        "EXPRESSION": expression,
        "SOURCE_REFERENCES": ["a.NAME"],
        "FIRM_VALUE_REFERENCES": [],
        "ORIGIN_STTM_ID": "sttm-1",
        "VERSION": version,
        "IS_LATEST": is_latest,
        "FAMILY_KEY": "STANDARDIZE_NAME",
        "SQL_HASH": custom_rule_sql_hash(expression),
        "STATUS": "ACTIVE",
    }


def test_save_inserts_a_new_attribute_expression():
    service = _service([])

    saved = service.save_rule("1", _payload(), user_id="USER")

    assert saved.reused is False
    assert saved.rule_name == "Standardize Name"
    assert saved.expression == "UPPER(a.NAME)"
    assert saved.source_references == ["a.NAME"]
    assert saved.family_key == "STANDARDIZE_NAME"
    assert any("INSERT INTO" in query.upper() for query in service._session.calls)


def test_save_reuses_the_same_sql_instead_of_inserting_another_copy():
    service = _service([_stored("UPPER(a.NAME)")])

    saved = service.save_rule("1", _payload(name="Another Name", expression="  UPPER(a.NAME)  "), user_id="USER")

    assert saved.reused is True
    assert saved.rule_id == "rule-1"
    assert saved.rule_name == "Standardize Name"
    assert not any("INSERT INTO" in query.upper() for query in service._session.calls)


def test_save_rejects_a_full_select_and_does_not_insert():
    service = _service([])

    with pytest.raises(AppValidationError):
        service.save_rule("1", _payload(expression="SELECT a.NAME FROM CUSTOMER a"), user_id="USER")

    assert not any("INSERT INTO" in query.upper() for query in service._session.calls)


def test_save_reports_a_name_conflict_without_changing_the_existing_rule():
    service = _service([_stored("LOWER(a.NAME)")])

    with pytest.raises(CustomRuleNameConflictError) as caught:
        service.save_rule("1", _payload(), user_id="USER")

    details = {item["field"]: item["message"] for item in caught.value.details}
    assert details["existing_rule_name"] == "Standardize Name"
    assert "suggested_name" not in details
    assert not any("INSERT INTO" in query.upper() for query in service._session.calls)


def test_save_accepts_a_name_the_user_chooses_when_another_name_exists():
    service = _service([_stored("LOWER(a.NAME)")])

    saved = service.save_rule("1", _payload(name="Standardize Name_v2", expression="UPPER(a.NAME)"), user_id="USER")

    assert saved.reused is False
    assert saved.rule_name == "Standardize Name_v2"
    assert saved.family_key == "STANDARDIZE_NAME_V2"
    assert any("INSERT INTO" in query.upper() for query in service._session.calls)


def test_overwrite_keeps_the_users_name_and_replaces_the_sql():
    service = _service([_stored("LOWER(a.NAME)")])
    payload = _payload()
    payload.on_conflict = "overwrite"

    saved = service.save_rule("1", payload, user_id="USER")

    assert saved.rule_id == "rule-1"
    assert saved.rule_name == "Standardize Name"
    assert saved.expression == "UPPER(a.NAME)"
    assert saved.version == 2
    assert any(query.upper().lstrip().startswith("UPDATE") for query in service._session.calls)
    assert not any("INSERT INTO" in query.upper() for query in service._session.calls)
    assert not any("_v2" in query for query in service._session.calls)


def test_list_returns_only_the_latest_active_rule():
    service = _service([
        _stored("LOWER(a.NAME)", version=1, is_latest=False),
        _stored("UPPER(a.NAME)", name="Standardize Name_v2", version=2, is_latest=True),
    ])

    listed = service.list_rules("1")

    assert [rule.rule_name for rule in listed] == ["Standardize Name_v2"]
    assert listed[0].is_latest is True


def test_rename_uses_the_name_the_admin_typed_and_leaves_the_sql():
    service = _service([_stored("UPPER(a.NAME)")])

    renamed = service.rename_rule("1", "rule-1", "Clean Customer Name", user_id="ADMIN")

    assert renamed.rule_name == "Clean Customer Name"
    assert renamed.expression == "UPPER(a.NAME)"
    assert renamed.version == 1
    update = next(query for query in service._session.calls if query.upper().lstrip().startswith("UPDATE"))
    assert "RULE_NAME" in update.upper()
    assert "EXPRESSION" not in update.upper()


def test_edit_replaces_the_sql_on_the_same_rule():
    service = _service([_stored("UPPER(a.NAME)")])

    edited = service.rename_rule(
        "1",
        "rule-1",
        "Clean Customer Name",
        expression="LOWER(a.NAME)",
        user_id="ADMIN",
    )

    assert edited.rule_name == "Clean Customer Name"
    assert edited.expression == "LOWER(a.NAME)"
    assert edited.version == 2
    update = next(query for query in service._session.calls if query.upper().lstrip().startswith("UPDATE"))
    assert "EXPRESSION" in update.upper()
    assert "LOWER(a.NAME)" in update


def test_edit_rejects_sql_already_saved_on_another_rule():
    other = _stored("LOWER(b.CITY)", name="City Rule")
    other["RULE_ID"] = "rule-2"
    service = _service([_stored("UPPER(a.NAME)"), other])

    with pytest.raises(AppValidationError, match="City Rule"):
        service.rename_rule(
            "1",
            "rule-1",
            "Standardize Name",
            expression="LOWER(b.CITY)",
            user_id="ADMIN",
        )


def test_rename_rejects_a_name_already_used_by_another_rule():
    other = _stored("LOWER(b.CITY)", name="Clean Customer Name")
    other["RULE_ID"] = "rule-2"
    service = _service([_stored("UPPER(a.NAME)"), other])

    with pytest.raises(CustomRuleNameConflictError):
        service.rename_rule("1", "rule-1", "Clean Customer Name", user_id="ADMIN")

    assert not any(query.upper().lstrip().startswith("UPDATE") for query in service._session.calls)


def test_delete_hides_the_rule_and_list_skips_it():
    inactive = _stored("UPPER(a.NAME)")
    inactive["STATUS"] = "INACTIVE"
    kept = _stored("LOWER(b.CITY)", name="Kept")
    kept["RULE_ID"] = "rule-2"
    service = _service([_stored("UPPER(a.NAME)")])

    deleted = service.delete_rule("1", "rule-1", user_id="ADMIN")

    assert deleted.status == "INACTIVE"
    assert deleted.expression == "UPPER(a.NAME)"
    update = next(query for query in service._session.calls if "STATUS = 'INACTIVE'" in query)
    assert "DELETE FROM" not in update.upper()

    hidden = _service([inactive, kept])
    assert [rule.rule_name for rule in hidden.list_rules("1")] == ["Kept"]


def test_delete_of_a_missing_rule_does_not_update():
    service = _service([_stored("UPPER(a.NAME)")])

    with pytest.raises(NotFoundError):
        service.delete_rule("1", "missing", user_id="ADMIN")

    assert not any(query.upper().lstrip().startswith("UPDATE") for query in service._session.calls)


def _principal(persona: AppPersona) -> CurrentPrincipal:
    return CurrentPrincipal(
        user_id=1,
        snowflake_user="USER",
        email="user@example.com",
        display_name="User",
        app_persona=persona,
        permissions=get_permissions(persona),
        snowflake_user_token="token",
    )


def _annotated_dependencies(endpoint):
    for annotation in inspect.get_annotations(endpoint, eval_str=True).values():
        for item in getattr(annotation, "__metadata__", ()):
            dependency = getattr(item, "dependency", None)
            if dependency is not None:
                yield dependency


def _admin_check(endpoint):
    for dependency in _annotated_dependencies(endpoint):
        if getattr(dependency, "__name__", "") == "dependency":
            return dependency
    raise AssertionError(f"{endpoint.__name__} is not limited to an admin")


def test_only_an_admin_can_pass_the_rename_and_delete_checks():
    import app.api  # Load the API package before the projects router.
    from app.routers.projects import (
        delete_project_custom_rule,
        rename_project_custom_rule,
        save_project_custom_rule,
    )

    assert app.api.router is not None
    for endpoint in (rename_project_custom_rule, delete_project_custom_rule):
        check = _admin_check(endpoint)
        publisher = SimpleNamespace(state=SimpleNamespace(current_principal=_principal(AppPersona.PUBLISHER)))
        with pytest.raises(HTTPException) as caught:
            check(publisher)
        assert caught.value.status_code == 403
        admin = SimpleNamespace(state=SimpleNamespace(current_principal=_principal(AppPersona.ADMIN)))
        assert check(admin).app_persona is AppPersona.ADMIN

    save_dependencies = list(_annotated_dependencies(save_project_custom_rule))
    assert all(getattr(dependency, "__name__", "") != "dependency" for dependency in save_dependencies)


def test_save_rejects_a_missing_project():
    service = _service([], project_exists=False)

    with pytest.raises(AppValidationError):
        service.save_rule("missing", _payload(), user_id="USER")

    assert not any("INSERT INTO" in query.upper() for query in service._session.calls)
