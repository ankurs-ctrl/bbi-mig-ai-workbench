"""Project custom-rule library.

This service reads and writes TBL_PROJECT_CUSTOM_RULES only. It does not
change mapping rows, firm values, or CTEs. A saved rule is a named
attribute expression. Applying it to a mapping is a later copy, not a
live link.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any

from snowflake.snowpark import Session
from sqlglot import exp, parse

from app.core.config import Settings
from app.core.exceptions import (
    AppValidationError,
    CustomRuleNameConflictError,
    NotFoundError,
    SnowflakeQueryError,
)
from app.core.mapping_contracts import valid_attribute_expression
from app.schema.project import ProjectCustomRuleRecord, ProjectCustomRuleSaveRequest

_ensured_tables: set[str] = set()


def custom_rule_family_key(name: str) -> str:
    """Stable key for the exact name the user typed."""
    return re.sub(r"[^A-Z0-9]+", "_", str(name or "").strip().upper()).strip("_")


def custom_rule_sql_hash(expression: str) -> str:
    """Same SQL with different spacing is the same rule."""
    normalized = re.sub(r"\s+", " ", str(expression or "")).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _source_references(expression: str) -> list[str]:
    try:
        parsed = parse(expression, read="snowflake")
    except Exception:
        return []
    if len(parsed) != 1 or parsed[0] is None:
        return []
    found: list[str] = []
    for node in parsed[0].find_all(exp.Column):
        reference = node.sql(dialect="snowflake")
        if reference and reference not in found:
            found.append(reference)
    return found


def _flag(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().upper() in {"TRUE", "1", "T", "YES"}


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return [text]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    return []


class CustomRuleService:
    def __init__(self, *, session: Session, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    @staticmethod
    def _quote_identifier(identifier: str) -> str:
        return '"' + identifier.replace('"', '""') + '"'

    @staticmethod
    def _quote_literal(value: Any) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    def _qualified_name(self, name: str) -> str:
        qualified_name = self._settings.qualify_metadata_object_name(name)
        parts = [part.strip() for part in qualified_name.split(".")]
        if len(parts) != 3 or not all(parts):
            raise SnowflakeQueryError(
                f"Expected fully qualified DATABASE.SCHEMA.OBJECT name, got '{qualified_name}'."
            )
        return ".".join(self._quote_identifier(part) for part in parts)

    @property
    def _rules_table(self) -> str:
        return self._qualified_name(self._settings.snowflake_project_custom_rules_table)

    @property
    def _projects_table(self) -> str:
        return self._qualified_name(self._settings.snowflake_projects_table)

    def ensure_table_exists(self) -> None:
        table_name = self._rules_table
        if table_name in _ensured_tables:
            return
        self._session.sql(
            f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                RULE_ID STRING NOT NULL,
                PROJECT_ID STRING NOT NULL,
                RULE_NAME VARCHAR(255) NOT NULL,
                DESCRIPTION TEXT,
                EXPRESSION TEXT NOT NULL,
                SOURCE_REFERENCES VARIANT,
                FIRM_VALUE_REFERENCES VARIANT,
                ORIGIN_STTM_ID STRING,
                VERSION NUMBER DEFAULT 1,
                IS_LATEST BOOLEAN DEFAULT TRUE,
                FAMILY_KEY STRING,
                SQL_HASH STRING,
                STATUS VARCHAR(20) DEFAULT 'ACTIVE',
                CREATED_BY VARCHAR(128),
                UPDATED_BY VARCHAR(128),
                CREATED_AT TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(),
                UPDATED_AT TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(),
                CONSTRAINT PK_PROJECT_CUSTOM_RULES PRIMARY KEY (RULE_ID)
            )
            """
        ).collect()
        _ensured_tables.add(table_name)

    def list_rules(self, project_id: str) -> list[ProjectCustomRuleRecord]:
        self.ensure_table_exists()
        rows = [
            row for row in self._active_rows(project_id) if _flag(row.get("IS_LATEST"), True)
        ]
        rows.sort(key=lambda row: str(row.get("RULE_NAME") or "").upper())
        return [self._record_from_row(row) for row in rows]

    def save_rule(
        self,
        project_id: str,
        payload: ProjectCustomRuleSaveRequest,
        *,
        user_id: str | None,
    ) -> ProjectCustomRuleRecord:
        self.ensure_table_exists()
        self._require_project(project_id)
        name = payload.rule_name.strip()
        expression = payload.expression.strip()
        family_key = custom_rule_family_key(name)
        if not name or not family_key:
            raise AppValidationError(
                message="Enter a rule name.",
                details=[{"field": "rule_name", "message": "Enter a rule name."}],
            )
        if not valid_attribute_expression(expression):
            raise AppValidationError(
                message="Enter one attribute expression, such as UPPER(a.NAME).",
                details=[{
                    "field": "expression",
                    "message": "The rule must be one attribute expression. A full SELECT is not saved.",
                }],
            )
        sql_hash = custom_rule_sql_hash(expression)
        description = (payload.description or "").strip() or None
        origin_sttm_id = (payload.origin_sttm_id or "").strip() or None
        references = _source_references(expression)
        active = self._active_rows(project_id)
        same_sql = [row for row in active if str(row.get("SQL_HASH") or "") == sql_hash]
        if same_sql:
            chosen = next((row for row in same_sql if _flag(row.get("IS_LATEST"), True)), same_sql[0])
            record = self._record_from_row(chosen)
            record.reused = True
            return record

        same_name = [
            row for row in active
            if str(row.get("RULE_NAME") or "").strip().upper() == name.upper()
            and _flag(row.get("IS_LATEST"), True)
        ]
        existing = same_name[0] if same_name else None
        if existing is not None and payload.on_conflict != "overwrite":
            raise CustomRuleNameConflictError(
                f"A custom rule named {existing.get('RULE_NAME')} already exists in this project. "
                "Overwrite it, or save it with a different name.",
                details=[
                    {"field": "existing_rule_id", "message": str(existing.get("RULE_ID") or "")},
                    {"field": "existing_rule_name", "message": str(existing.get("RULE_NAME") or "")},
                    {"field": "existing_version", "message": str(int(existing.get("VERSION") or 1))},
                ],
            )
        if existing is not None:
            return self._overwrite_rule(
                project_id,
                existing,
                name=name,
                expression=expression,
                description=description,
                origin_sttm_id=origin_sttm_id,
                references=references,
                family_key=family_key,
                sql_hash=sql_hash,
                user_id=user_id,
            )

        rule_id = str(uuid.uuid4())
        self._session.sql(
            f"""
            INSERT INTO {self._rules_table} (
                RULE_ID, PROJECT_ID, RULE_NAME, DESCRIPTION, EXPRESSION,
                SOURCE_REFERENCES, FIRM_VALUE_REFERENCES, ORIGIN_STTM_ID,
                VERSION, IS_LATEST, FAMILY_KEY, SQL_HASH, STATUS,
                CREATED_BY, UPDATED_BY
            )
            SELECT
                {self._quote_literal(rule_id)},
                {self._quote_literal(str(project_id))},
                {self._quote_literal(name)},
                {self._quote_literal(description) if description else "NULL"},
                {self._quote_literal(expression)},
                PARSE_JSON({self._quote_literal(json.dumps(references))}),
                PARSE_JSON('[]'),
                {self._quote_literal(origin_sttm_id) if origin_sttm_id else "NULL"},
                1,
                TRUE,
                {self._quote_literal(family_key)},
                {self._quote_literal(sql_hash)},
                'ACTIVE',
                {self._quote_literal(user_id) if user_id else "NULL"},
                {self._quote_literal(user_id) if user_id else "NULL"}
            """
        ).collect()
        return ProjectCustomRuleRecord(
            rule_id=rule_id,
            project_id=str(project_id),
            rule_name=name,
            description=description,
            expression=expression,
            source_references=references,
            firm_value_references=[],
            origin_sttm_id=origin_sttm_id,
            version=1,
            is_latest=True,
            family_key=family_key,
            sql_hash=sql_hash,
            status="ACTIVE",
            created_by=user_id,
            updated_by=user_id,
            reused=False,
        )

    def _overwrite_rule(
        self,
        project_id: str,
        existing: dict[str, Any],
        *,
        name: str,
        expression: str,
        description: str | None,
        origin_sttm_id: str | None,
        references: list[str],
        family_key: str,
        sql_hash: str,
        user_id: str | None,
    ) -> ProjectCustomRuleRecord:
        """Replace the SQL on the named rule. The name stays whatever the user saved."""
        rule_id = str(existing.get("RULE_ID") or "")
        version = int(existing.get("VERSION") or 1) + 1
        self._session.sql(
            f"""
            UPDATE {self._rules_table}
            SET
                RULE_NAME = {self._quote_literal(name)},
                DESCRIPTION = {self._quote_literal(description) if description else "NULL"},
                EXPRESSION = {self._quote_literal(expression)},
                SOURCE_REFERENCES = PARSE_JSON({self._quote_literal(json.dumps(references))}),
                ORIGIN_STTM_ID = {self._quote_literal(origin_sttm_id) if origin_sttm_id else "NULL"},
                VERSION = {version},
                IS_LATEST = TRUE,
                FAMILY_KEY = {self._quote_literal(family_key)},
                SQL_HASH = {self._quote_literal(sql_hash)},
                UPDATED_BY = {self._quote_literal(user_id) if user_id else "NULL"},
                UPDATED_AT = CURRENT_TIMESTAMP()
            WHERE RULE_ID = {self._quote_literal(rule_id)}
              AND TO_VARCHAR(PROJECT_ID) = {self._quote_literal(project_id)}
            """
        ).collect()
        return ProjectCustomRuleRecord(
            rule_id=rule_id,
            project_id=str(project_id),
            rule_name=name,
            description=description,
            expression=expression,
            source_references=references,
            firm_value_references=_string_list(existing.get("FIRM_VALUE_REFERENCES")),
            origin_sttm_id=origin_sttm_id,
            version=version,
            is_latest=True,
            family_key=family_key,
            sql_hash=sql_hash,
            status=str(existing.get("STATUS") or "ACTIVE"),
            created_by=str(existing.get("CREATED_BY") or "") or None,
            updated_by=user_id,
            created_at=existing.get("CREATED_AT"),
            reused=False,
        )

    def rename_rule(
        self,
        project_id: str,
        rule_id: str,
        rule_name: str,
        *,
        expression: str | None = None,
        user_id: str | None,
    ) -> ProjectCustomRuleRecord:
        """Change this rule's name and, when supplied, its SQL. Other mappings keep the SQL they copied."""
        self.ensure_table_exists()
        self._require_project(project_id)
        name = rule_name.strip()
        family_key = custom_rule_family_key(name)
        if not name or not family_key:
            raise AppValidationError(
                message="Enter a rule name.",
                details=[{"field": "rule_name", "message": "Enter a rule name."}],
            )
        existing = self._latest_rule(project_id, rule_id)
        active = self._active_rows(project_id)
        taken = [
            row for row in active
            if str(row.get("RULE_ID") or "") != str(rule_id)
            and str(row.get("RULE_NAME") or "").strip().upper() == name.upper()
            and _flag(row.get("IS_LATEST"), True)
        ]
        if taken:
            other = taken[0]
            raise CustomRuleNameConflictError(
                f"A custom rule named {other.get('RULE_NAME')} already exists in this project.",
                details=[
                    {"field": "existing_rule_id", "message": str(other.get("RULE_ID") or "")},
                    {"field": "existing_rule_name", "message": str(other.get("RULE_NAME") or "")},
                    {"field": "existing_version", "message": str(int(other.get("VERSION") or 1))},
                ],
            )
        next_expression = (expression if expression is not None else str(existing.get("EXPRESSION") or "")).strip()
        if not next_expression:
            raise AppValidationError(
                message="Enter the SQL for this rule.",
                details=[{"field": "expression", "message": "Enter the SQL for this rule."}],
            )
        sql_hash = custom_rule_sql_hash(next_expression)
        sql_changed = sql_hash != str(existing.get("SQL_HASH") or "")
        references = _source_references(next_expression) if sql_changed else _string_list(existing.get("SOURCE_REFERENCES"))
        version = int(existing.get("VERSION") or 1)
        if sql_changed:
            if not valid_attribute_expression(next_expression):
                raise AppValidationError(
                    message="Enter one attribute expression, such as UPPER(a.NAME).",
                    details=[{
                        "field": "expression",
                        "message": "The rule must be one attribute expression. A full SELECT is not saved.",
                    }],
                )
            duplicate = next(
                (
                    row for row in active
                    if str(row.get("RULE_ID") or "") != str(rule_id)
                    and str(row.get("SQL_HASH") or "") == sql_hash
                    and _flag(row.get("IS_LATEST"), True)
                ),
                None,
            )
            if duplicate is not None:
                raise AppValidationError(
                    message=f"This SQL is already saved as {duplicate.get('RULE_NAME')}.",
                    details=[{
                        "field": "expression",
                        "message": str(duplicate.get("RULE_NAME") or ""),
                    }],
                )
            version += 1
        expression_sql = (
            f"EXPRESSION = {self._quote_literal(next_expression)},\n"
            f"                SOURCE_REFERENCES = PARSE_JSON({self._quote_literal(json.dumps(references))}),\n"
            f"                VERSION = {version},\n"
            f"                SQL_HASH = {self._quote_literal(sql_hash)},\n"
            if sql_changed
            else ""
        )
        self._session.sql(
            f"""
            UPDATE {self._rules_table}
            SET
                RULE_NAME = {self._quote_literal(name)},
                FAMILY_KEY = {self._quote_literal(family_key)},
                {expression_sql}UPDATED_BY = {self._quote_literal(user_id) if user_id else "NULL"},
                UPDATED_AT = CURRENT_TIMESTAMP()
            WHERE RULE_ID = {self._quote_literal(rule_id)}
              AND TO_VARCHAR(PROJECT_ID) = {self._quote_literal(project_id)}
              AND COALESCE(STATUS, 'ACTIVE') = 'ACTIVE'
            """
        ).collect()
        record = self._record_from_row(existing)
        record.rule_name = name
        record.family_key = family_key
        record.expression = next_expression
        record.version = version
        record.sql_hash = sql_hash
        record.source_references = references
        record.updated_by = user_id
        return record

    def delete_rule(
        self,
        project_id: str,
        rule_id: str,
        *,
        user_id: str | None,
    ) -> ProjectCustomRuleRecord:
        """Hide the library rule. Mappings that already copied its SQL keep that SQL."""
        self.ensure_table_exists()
        self._require_project(project_id)
        existing = self._latest_rule(project_id, rule_id)
        self._session.sql(
            f"""
            UPDATE {self._rules_table}
            SET
                STATUS = 'INACTIVE',
                UPDATED_BY = {self._quote_literal(user_id) if user_id else "NULL"},
                UPDATED_AT = CURRENT_TIMESTAMP()
            WHERE RULE_ID = {self._quote_literal(rule_id)}
              AND TO_VARCHAR(PROJECT_ID) = {self._quote_literal(project_id)}
              AND COALESCE(STATUS, 'ACTIVE') = 'ACTIVE'
            """
        ).collect()
        record = self._record_from_row(existing)
        record.status = "INACTIVE"
        record.updated_by = user_id
        return record

    def _latest_rule(self, project_id: str, rule_id: str) -> dict[str, Any]:
        matches = [
            row for row in self._active_rows(project_id)
            if str(row.get("RULE_ID") or "") == str(rule_id) and _flag(row.get("IS_LATEST"), True)
        ]
        if not matches:
            raise NotFoundError(f"Custom rule {rule_id} was not found in this project.")
        return matches[0]

    def _require_project(self, project_id: str) -> None:
        rows = self._session.sql(
            f"""
            SELECT PROJECT_ID
            FROM {self._projects_table}
            WHERE TO_VARCHAR(PROJECT_ID) = {self._quote_literal(project_id)}
              AND COALESCE(STATUS, 'ACTIVE') NOT IN ('ARCHIVED', 'DELETED')
            LIMIT 1
            """
        ).collect()
        if not rows:
            raise AppValidationError(
                message=f"Project {project_id} was not found.",
                details=[{"field": "project_id", "message": "Project does not exist."}],
            )

    def _active_rows(self, project_id: str) -> list[dict[str, Any]]:
        rows = self._session.sql(
            f"""
            SELECT *
            FROM {self._rules_table}
            WHERE TO_VARCHAR(PROJECT_ID) = {self._quote_literal(project_id)}
              AND COALESCE(STATUS, 'ACTIVE') = 'ACTIVE'
            """
        ).collect()
        return [
            row.as_dict()
            for row in rows
            if str(row.as_dict().get("STATUS") or "ACTIVE").upper() == "ACTIVE"
        ]

    @staticmethod
    def _record_from_row(row: dict[str, Any]) -> ProjectCustomRuleRecord:
        return ProjectCustomRuleRecord(
            rule_id=str(row.get("RULE_ID") or ""),
            project_id=str(row.get("PROJECT_ID") or ""),
            rule_name=str(row.get("RULE_NAME") or ""),
            description=str(row.get("DESCRIPTION") or "") or None,
            expression=str(row.get("EXPRESSION") or ""),
            source_references=_string_list(row.get("SOURCE_REFERENCES")),
            firm_value_references=_string_list(row.get("FIRM_VALUE_REFERENCES")),
            origin_sttm_id=str(row.get("ORIGIN_STTM_ID") or "") or None,
            version=int(row.get("VERSION") or 1),
            is_latest=_flag(row.get("IS_LATEST"), True),
            family_key=str(row.get("FAMILY_KEY") or ""),
            sql_hash=str(row.get("SQL_HASH") or ""),
            status=str(row.get("STATUS") or "ACTIVE"),
            created_by=str(row.get("CREATED_BY") or "") or None,
            updated_by=str(row.get("UPDATED_BY") or "") or None,
            created_at=row.get("CREATED_AT"),
            updated_at=row.get("UPDATED_AT"),
        )
