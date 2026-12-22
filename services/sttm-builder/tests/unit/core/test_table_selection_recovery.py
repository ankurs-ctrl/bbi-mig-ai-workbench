from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from snowflake.connector.constants import FIELD_NAME_TO_ID
from snowflake.connector.cursor import ResultMetadata

from app.core.exceptions import SnowflakeQueryError
from app.core.table_selection import TableSelectionService, _CACHE, _cached
from app.schema.common import TableRef
from app.schema.table_selection import TableAttributes


def _field(name="ID", kind="FIXED", *, size=None, precision=38, scale=0, nullable=False):
    return ResultMetadata(name, FIELD_NAME_TO_ID[kind], None, size, precision, scale, nullable)


def _service():
    session = MagicMock()
    session.sql.return_value.collect.return_value = []
    settings = MagicMock(
        table_selection_cache_seconds=60,
        table_selection_stale_if_error_seconds=86400,
    )
    service = TableSelectionService(MagicMock(session=session), settings, str(uuid4()))
    cursor = session.connection.cursor.return_value.__enter__.return_value
    cursor.description = [_field()]
    return service, session, cursor


@pytest.mark.parametrize("count", [500, 591])
def test_empty_shared_metadata_recovers_every_column_without_fetching_data(count):
    service, session, cursor = _service()
    cursor.description = [
        _field(f"COLUMN_{index}", "TEXT", size=16777216, nullable=True)
        for index in range(count)
    ]

    result = service.list_attributes_for_tables(["SHARED.SOURCE.CONTACTS"])

    assert len(result[0].columns) == count
    assert [column.column_name for column in result[0].columns] == [
        field.name for field in cursor.description
    ]
    assert [column.ordinal_position for column in result[0].columns] == list(range(1, count + 1))
    assert {column.data_type for column in result[0].columns} == {"VARCHAR(16777216)"}
    assert all(column.is_nullable == "YES" and column.comment is None for column in result[0].columns)
    cursor.execute.assert_called_once_with('SELECT * FROM "SHARED"."SOURCE"."CONTACTS" WHERE 1=0')
    cursor.fetchall.assert_not_called()
    session.connection.cursor.return_value.__exit__.assert_called_once()
    assert service.list_attributes_for_tables(["SHARED.SOURCE.CONTACTS"]) == result
    assert session.connection.cursor.call_count == 1


def test_only_missing_table_is_recovered_and_optional_keys_are_retained():
    service, session, cursor = _service()
    column_query = MagicMock()
    column_query.collect.return_value = [{
        "TABLE_SCHEMA": "SOURCE", "TABLE_NAME": "VISIBLE", "COLUMN_NAME": "ID",
        "DATA_TYPE": "NUMBER", "IS_NULLABLE": "NO", "ORDINAL_POSITION": 1,
        "COMMENT": "Preserved description",
    }]
    key_query = MagicMock()
    key_query.collect.side_effect = RuntimeError("Optional key view unavailable")
    primary_query = MagicMock()
    primary_query.collect.return_value = [{"column_name": "ID"}]
    foreign_query = MagicMock()
    foreign_query.collect.return_value = [{"fk_column_name": "ParentId"}]
    session.sql.side_effect = [column_query, key_query, primary_query, foreign_query]
    cursor.description = [_field(), _field("ParentId", nullable=True)]

    result = service.list_attributes_for_tables(["DB.SOURCE.HIDDEN", "DB.SOURCE.VISIBLE"])

    assert [table.table.table for table in result] == ["HIDDEN", "VISIBLE"]
    assert result[0].columns[0].is_primary_key
    assert result[0].columns[1].is_foreign_key
    assert result[1].columns[0].comment == "Preserved description"
    cursor.execute.assert_called_once_with('SELECT * FROM "DB"."SOURCE"."HIDDEN" WHERE 1=0')


def test_missing_metadata_in_one_database_does_not_replace_another_database():
    service, session, cursor = _service()

    def query(sql, params=None):
        statement = MagicMock()
        statement.collect.return_value = []
        if 'FROM "NATIVE".INFORMATION_SCHEMA.COLUMNS' in sql:
            statement.collect.return_value = [{
                "TABLE_SCHEMA": "PUBLIC", "TABLE_NAME": "USERS", "COLUMN_NAME": "NAME",
                "DATA_TYPE": "TEXT", "IS_NULLABLE": "YES", "ORDINAL_POSITION": 1,
            }]
        return statement

    session.sql.side_effect = query
    result = service.list_attributes_for_tables(["SHARED.SRC.CONTACTS", "NATIVE.PUBLIC.USERS"])
    assert [table.columns[0].column_name for table in result] == ["ID", "NAME"]
    cursor.execute.assert_called_once_with('SELECT * FROM "SHARED"."SRC"."CONTACTS" WHERE 1=0')


def test_query_result_preserves_literal_column_names_and_quotes_each_identifier():
    service, _, cursor = _service()
    cursor.description = [_field('mixed Case'), _field('a"b'), _field('"quoted"')]
    columns = service._columns_from_query_result('DB"X', "a.b", "t';DROP TABLE x;--")
    assert [column.column_name for column in columns] == ['mixed Case', 'a"b', '"quoted"']
    cursor.execute.assert_called_once_with(
        'SELECT * FROM "DB""X"."a.b"."t\';DROP TABLE x;--" WHERE 1=0'
    )


@pytest.mark.parametrize("field, expected", [
    (_field(precision=12, scale=4), "NUMBER(12,4)"),
    (_field(scale=0), "NUMBER(38,0)"),
    (_field(scale=None), "DECFLOAT"),
    (_field(kind="TEXT", size=50), "VARCHAR(50)"),
    (_field(kind="BINARY", size=512), "BINARY(512)"),
    (_field(kind="REAL"), "FLOAT"),
    (_field(kind="BOOLEAN"), "BOOLEAN"),
    (_field(kind="DATE"), "DATE"),
    (_field(kind="TIME", scale=9), "TIME(9)"),
    (_field(kind="TIMESTAMP_NTZ", scale=6), "TIMESTAMP_NTZ(6)"),
    (_field(kind="TIMESTAMP_LTZ", scale=9), "TIMESTAMP_LTZ(9)"),
    (_field(kind="TIMESTAMP_TZ", scale=9), "TIMESTAMP_TZ(9)"),
    (_field(kind="VARIANT"), "VARIANT"),
    (_field(kind="ARRAY"), "ARRAY"),
    (_field(kind="OBJECT"), "OBJECT"),
])
def test_query_result_types_are_sql_types(field, expected):
    assert TableSelectionService._query_result_type(field) == expected


def test_single_column_path_uses_the_same_recovery():
    service, session, cursor = _service()
    dataframe = session.table.return_value
    dataframe.select.return_value = dataframe
    dataframe.filter.return_value = dataframe
    dataframe.sort.return_value = dataframe
    dataframe.collect.return_value = []
    service._primary_key_columns = MagicMock(return_value={"ID"})
    service._foreign_key_columns = MagicMock(return_value=set())

    columns = service._list_columns("DB", "SRC", "CONTACTS")

    assert columns[0].is_primary_key
    assert columns[0].is_nullable == "NO"
    assert columns[0].ordinal_position == 1
    cursor.execute.assert_called_once()


@pytest.mark.parametrize("failure", ["empty", "denied", "unknown_type"])
def test_recovery_failure_is_explicit_and_never_cached(failure):
    service, session, cursor = _service()
    if failure == "empty":
        cursor.description = []
    elif failure == "denied":
        cursor.execute.side_effect = RuntimeError("Object does not exist or not authorized")
    else:
        cursor.description = [ResultMetadata("ID", 99999, None, None, None, None, True)]
    for _ in range(2):
        with pytest.raises(SnowflakeQueryError, match="same-caller schema discovery failed"):
            service.list_attributes_for_tables(["DB.SRC.CONTACTS"])
    assert session.connection.cursor.call_count == 2
    assert service._cache_key("attributes:v2:DB.SRC.CONTACTS") not in _CACHE


def test_information_schema_errors_propagate_without_recovery():
    service, session, _ = _service()
    session.sql.return_value.collect.side_effect = RuntimeError("Access denied")
    with pytest.raises(SnowflakeQueryError, match="Failed to list columns"):
        service.list_attributes_for_tables(["DB.SRC.CONTACTS"])
    session.connection.cursor.assert_not_called()


def test_old_empty_cache_entry_is_not_reused(monkeypatch):
    service, _, cursor = _service()
    monkeypatch.setattr("app.core.table_selection.time.monotonic", lambda: 10)
    old_key = service._cache_key("attributes:DB.SRC.CONTACTS")
    old_result = [TableAttributes(table=TableRef(database="DB", schema="SRC", table="CONTACTS"), columns=[])]
    _CACHE[old_key] = (100, 10, old_result)
    try:
        assert len(service.list_attributes_for_tables(["DB.SRC.CONTACTS"])[0].columns) == 1
        cursor.execute.assert_called_once()
    finally:
        _CACHE.pop(old_key, None)


def test_expired_attribute_cache_does_not_mask_new_caller_denial(monkeypatch):
    service, _, cursor = _service()
    clock = [10.0]
    monkeypatch.setattr("app.core.table_selection.time.monotonic", lambda: clock[0])
    assert service.list_attributes_for_tables(["DB.SRC.CONTACTS"])[0].columns
    clock[0] = 71.0
    cursor.execute.side_effect = RuntimeError("CALLER SELECT required")
    with pytest.raises(SnowflakeQueryError, match="CALLER SELECT required"):
        service.list_attributes_for_tables(["DB.SRC.CONTACTS"])


def test_disabled_stale_fallback_is_disabled_even_at_zero_age(monkeypatch):
    monkeypatch.setattr("app.core.table_selection.time.monotonic", lambda: 10)
    key = str(uuid4())
    _CACHE[key] = (9, 10, ["stale"])
    try:
        def denied():
            raise RuntimeError("Denied")

        with pytest.raises(RuntimeError, match="Denied"):
            _cached(key, denied, ttl_seconds=60, stale_if_error_seconds=0)
    finally:
        _CACHE.pop(key, None)


def test_empty_selection_issues_no_queries():
    service, session, _ = _service()
    assert service.list_attributes_for_tables([]) == []
    session.sql.assert_not_called()
    session.connection.cursor.assert_not_called()