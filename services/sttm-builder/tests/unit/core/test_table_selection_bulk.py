import json
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

from app.core.table_selection import TableSelectionService, _cached
from app.schema.common import TableRef


def _service() -> tuple[TableSelectionService, MagicMock]:
    session = MagicMock()
    client = MagicMock(session=session)
    settings = MagicMock()
    settings.resolved_semantic_views_table = "REGISTRY.DB.LATEST_TABLES"
    settings.resolved_relationships_procedure = ""
    settings.table_selection_cache_seconds = 3600
    settings.table_selection_stale_if_error_seconds = 86400
    return TableSelectionService(client, settings), session


def test_attributes_are_loaded_with_two_set_based_queries_per_database() -> None:
    service, session = _service()
    column_query = MagicMock()
    column_query.collect.return_value = [
        {
            "TABLE_SCHEMA": "SRC",
            "TABLE_NAME": "CUSTOMER",
            "COLUMN_NAME": "ID",
            "DATA_TYPE": "NUMBER",
            "IS_NULLABLE": "NO",
            "ORDINAL_POSITION": 1,
            "COMMENT": None,
        },
        {
            "TABLE_SCHEMA": "SRC",
            "TABLE_NAME": "NOTE",
            "COLUMN_NAME": "CUSTOMER_ID",
            "DATA_TYPE": "NUMBER",
            "IS_NULLABLE": "YES",
            "ORDINAL_POSITION": 1,
            "COMMENT": None,
        },
    ]
    key_query = MagicMock()
    key_query.collect.return_value = [
        {
            "TABLE_SCHEMA": "SRC",
            "TABLE_NAME": "CUSTOMER",
            "COLUMN_NAME": "ID",
            "CONSTRAINT_TYPE": "PRIMARY KEY",
        }
    ]
    session.sql.side_effect = [column_query, key_query]

    result = service._list_attributes_for_tables_uncached(
        ["DB.SRC.CUSTOMER", "DB.SRC.NOTE"]
    )

    assert session.sql.call_count == 2
    assert [item.table.table for item in result] == ["CUSTOMER", "NOTE"]
    assert result[0].columns[0].is_primary_key is True
    assert result[1].columns[0].column_name == "CUSTOMER_ID"


def _rows(sql_calls, schema_rows):
    """Answer each catalog statement with the rows of the schema it filters."""
    def query(sql, params=None):
        statement = MagicMock()
        schema = next((value for value in params or [] if value in schema_rows), None)
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            statement.collect.return_value = schema_rows.get(schema, [])
        else:
            statement.collect.return_value = []
        sql_calls.append((sql, params))
        return statement
    return query


def _column(schema, table, name, position=1):
    return {"TABLE_SCHEMA": schema, "TABLE_NAME": table, "COLUMN_NAME": name, "DATA_TYPE": "NUMBER",
            "IS_NULLABLE": "YES", "ORDINAL_POSITION": position, "COMMENT": None}


def test_each_schema_is_read_with_its_own_statements_and_no_upper() -> None:
    # One schema per statement and plain equality let Snowflake read only that
    # schema's metadata; UPPER() or an OR across schemas scans the database.
    service, session = _service()
    calls: list = []
    session.sql.side_effect = _rows(calls, {
        "SRC": [_column("SRC", "CUSTOMER", "ID")],
        "REF": [_column("REF", "STATE_CODES", "STATE_CODE"), _column("REF", "COUNTRY_CODES", "COUNTRY_CODE")],
    })

    result = service._list_attributes_for_tables_uncached(
        ["DB.SRC.CUSTOMER", "DB.REF.STATE_CODES", "DB.REF.COUNTRY_CODES"]
    )

    assert len(calls) == 4
    assert all("UPPER(" not in sql and " OR " not in sql for sql, _ in calls)
    column_params = [params for sql, params in calls if "INFORMATION_SCHEMA.COLUMNS" in sql]
    assert sorted(params[0] for params in column_params) == ["REF", "SRC"]
    assert all(sum(value in {"REF", "SRC"} for value in params) == 1 for params in column_params)
    assert [item.columns[0].column_name for item in result] == ["ID", "STATE_CODE", "COUNTRY_CODE"]


def test_requested_spelling_still_matches_catalog_case_insensitively() -> None:
    service, session = _service()
    calls: list = []
    session.sql.side_effect = _rows(calls, {"SRC": [_column("SRC", "CUSTOMER", "ID")]})

    result = service._list_attributes_for_tables_uncached(["DB.src.customer"])

    column_params = next(params for sql, params in calls if "INFORMATION_SCHEMA.COLUMNS" in sql)
    assert {"src", "SRC", "customer", "CUSTOMER"} <= set(column_params)
    assert result[0].columns[0].column_name == "ID"


def test_rows_for_tables_that_were_not_requested_are_ignored() -> None:
    service, session = _service()
    calls: list = []
    session.sql.side_effect = _rows(calls, {"SRC": [_column("SRC", "CUSTOMER", "ID"), _column("SRC", "OTHER", "X")]})

    result = service._list_attributes_for_tables_uncached(["DB.SRC.CUSTOMER"])

    assert [column.column_name for column in result[0].columns] == ["ID"]


def test_table_browsing_uses_catalog_counts_without_scanning_source_data() -> None:
    service, session = _service()
    table_query = MagicMock()
    table_query.collect.return_value = [
        {
            "name": "CUSTOMER",
            "rows": 42,
            "comment": "Customer master",
        }
    ]
    count_query = MagicMock()
    count_query.collect.return_value = [{"TABLE_NAME": "CUSTOMER", "COLUMN_COUNT": 37}]
    session.sql.side_effect = [table_query, count_query]

    result = service._list_tables_uncached("DB", "SRC")

    assert session.sql.call_count == 2
    assert "SHOW TABLES" in session.sql.call_args_list[0].args[0]
    assert "INFORMATION_SCHEMA.COLUMNS" in session.sql.call_args_list[1].args[0]
    assert session.sql.call_args_list[1].kwargs["params"] == ["SRC"]
    assert result[0].table_name == "CUSTOMER"
    assert result[0].row_count == 42
    assert result[0].column_count == 37


def test_relationships_use_one_semantic_query_for_large_selection(monkeypatch) -> None:
    service, session = _service()
    # Learned joins are a separate lookup with their own tests.
    monkeypatch.setattr(
        "app.core.relationship_learning.RelationshipLearningService.learned_edges",
        lambda self, tables: [],
    )
    semantic_query = MagicMock()
    semantic_query.collect.return_value = [
        {
            "FQN": "DB.SRC.NOTE",
            "RELATIONSHIPS": json.dumps(
                {
                    "outgoing": [
                        {
                            "schema": "SRC",
                            "table": "CUSTOMER",
                            "constraint_name": "FK_NOTE_CUSTOMER",
                            "confidence": "HIGH",
                            "column_mappings": [
                                {"fk_column": "CUSTOMER_ID", "pk_column": "ID"}
                            ],
                        }
                    ],
                    "incoming": [],
                }
            ),
            "ATTRIBUTES": None,
        }
    ]
    session.sql.return_value = semantic_query
    tables = [
        TableRef(database="DB", schema="SRC", table=name)
        for name in ("NOTE", "CUSTOMER", "ADDRESS", "STATUS")
    ]

    result = service._list_relationships_for_tables_uncached(tables)

    assert session.sql.call_count == 1
    assert len(result) == 1
    assert result[0].left_table.table == "NOTE"
    assert result[0].right_table.table == "CUSTOMER"
    assert result[0].conditions[0].left_column == "CUSTOMER_ID"


def test_relationship_discovery_reuses_active_lookup_for_full_recommendations() -> None:
    service, _ = _service()
    relationships = [
        MagicMock(review_required=False),
        MagicMock(review_required=True),
    ]
    service.list_relationships_for_tables = MagicMock(return_value=relationships)
    tables = [TableRef(database="DB", schema="SRC", table="NOTE")]

    active, recommendations = service.list_relationship_discovery_for_tables(tables)

    assert active == [relationships[0]]
    assert recommendations == relationships
    service.list_relationships_for_tables.assert_called_once_with(tables)


def test_relationship_lookup_returns_active_and_review_semantic_confidences() -> None:
    service, _ = _service()
    note = TableRef(database="DB", schema="SRC", table="NOTE")
    customer = TableRef(database="DB", schema="SRC", table="CUSTOMER")
    address = TableRef(database="DB", schema="SRC", table="ADDRESS")
    service._settings.low_confidence_join_review_v1 = True
    service._semantic_knowledge.relationship_payloads = MagicMock(
        return_value={
            note.qualified_name.upper(): {
                "outgoing": [
                    {
                        "schema": "SRC",
                        "table": "CUSTOMER",
                        "confidence": "HIGH",
                        "column_mappings": [{"fk_column": "CUSTOMER_ID", "pk_column": "ID"}],
                        "source": "SEMANTIC_VIEW",
                    }
                ],
                "incoming": [],
                "review_outgoing": [
                    {
                        "schema": "SRC",
                        "table": "ADDRESS",
                        "confidence": "MEDIUM",
                        "column_mappings": [{"fk_column": "ADDRESS_ID", "pk_column": "ID"}],
                        "source": "SEMANTIC_VIEW",
                        "review_reason": "Needs human review.",
                    }
                ],
                "review_incoming": [],
            },
            customer.qualified_name.upper(): {"outgoing": [], "incoming": []},
            address.qualified_name.upper(): {"outgoing": [], "incoming": []},
        }
    )

    result = service._list_relationships_for_tables_uncached([note, customer, address])

    assert len(result) == 2
    assert {item.review_required for item in result} == {False, True}
    assert next(item for item in result if item.review_required).review_reason == "Needs human review."


def test_cross_database_relationship_preserves_endpoint_identity() -> None:
    service, _ = _service()
    left = TableRef(database="DB", schema="SRC", table="NOTE")
    right = TableRef(database="OTHER", schema="SRC", table="CUSTOMER")
    service._semantic_knowledge.relationship_payloads = MagicMock(return_value={
        left.qualified_name: {"outgoing": [{"database": "OTHER", "schema": "SRC", "table": "CUSTOMER",
            "confidence": "HIGH", "column_mappings": [{"fk_column": "CUSTOMER_ID", "pk_column": "ID"}]}]},
        right.qualified_name: {"outgoing": []},
    })
    result = service._list_relationships_for_tables_uncached([left, right])
    assert len(result) == 1
    assert result[0].right_table == right


def test_single_table_column_lookup_used_by_derived_validation() -> None:
    service, session = _service()
    service._primary_key_columns = MagicMock(return_value={"ID"})
    service._foreign_key_columns = MagicMock(return_value=set())
    dataframe = session.table.return_value
    dataframe.select.return_value = dataframe
    dataframe.filter.return_value = dataframe
    dataframe.sort.return_value = dataframe
    dataframe.collect.return_value = [
        {
            "COLUMN_NAME": "ID",
            "DATA_TYPE": "NUMBER",
            "IS_NULLABLE": "NO",
            "ORDINAL_POSITION": 1,
            "COMMENT": "Contact identifier",
        }
    ]

    result = service._list_columns("DB", "SRC", "CONTACTS")

    assert len(result) == 1
    assert result[0].column_name == "ID"
    assert result[0].is_primary_key is True
    dataframe.filter.assert_called_once()


def test_catalog_metadata_is_reused_within_configured_ttl() -> None:
    service, session = _service()
    service._cache_prefix = f"test-{uuid.uuid4()}"
    query = MagicMock()
    query.collect.return_value = [{"name": "DB", "created_on": datetime.now(UTC)}]
    session.sql.return_value = query

    first = service.list_databases()
    second = service.list_databases()

    assert first == second
    assert session.sql.call_count == 1


def test_expired_catalog_can_fall_back_when_snowflake_is_unavailable(monkeypatch) -> None:
    clock = [10.0]
    monkeypatch.setattr("app.core.table_selection.time.monotonic", lambda: clock[0])
    key = f"stale-{uuid.uuid4()}"

    assert _cached(
        key,
        lambda: ["DB"],
        ttl_seconds=1,
        stale_if_error_seconds=60,
    ) == ["DB"]
    clock[0] = 12.0

    def unavailable() -> list[str]:
        raise RuntimeError("Snowflake unavailable")

    assert _cached(
        key,
        unavailable,
        ttl_seconds=1,
        stale_if_error_seconds=60,
    ) == ["DB"]
