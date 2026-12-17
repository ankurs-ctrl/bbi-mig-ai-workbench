from app.core.sql_parser import parse_sql_document


CTE_QUERY = """
USE WAREHOUSE ETL_WH;
USE ROLE ETL_ROLE;
USE DATABASE DB1;
USE SCHEMA RAW;
WITH base AS (
  SELECT a.id, a.region, b.name
  FROM accounts a
  JOIN owners b ON b.account_id = a.id AND a.region = b.region
),
final AS (SELECT * FROM base f)
SELECT f.id AS ID, UPPER(f.name) AS NAME, COUNT(*) AS CNT
FROM final f
LEFT JOIN DB2.REF.lookup l ON f.id = l.id
WHERE f.id > 1
GROUP BY 1, 2
QUALIFY ROW_NUMBER() OVER (PARTITION BY f.id ORDER BY f.id) = 1
ORDER BY 1
"""


def test_use_warehouse_and_role_do_not_change_name_resolution() -> None:
    parsed = parse_sql_document(CTE_QUERY)

    assert parsed.use_context == {"database": "DB1", "schema": "RAW"}
    assert set(parsed.source_tables) == {
        "DB1.RAW.accounts",
        "DB1.RAW.owners",
        "DB2.REF.lookup",
    }
    assert not any(name.startswith("ETL_") for name in parsed.source_tables)


def test_bare_use_selects_database_and_dotted_use_selects_schema() -> None:
    database_only = parse_sql_document("USE DB9; SELECT * FROM S.T")
    dotted = parse_sql_document("USE DB9.S9; SELECT * FROM T")

    assert database_only.source_tables == ["DB9.S.T"]
    assert dotted.source_tables == ["DB9.S9.T"]


def test_driving_relation_follows_cte_chain_to_physical_table() -> None:
    parsed = parse_sql_document(CTE_QUERY)

    assert parsed.driving_relation == "final"
    assert parsed.driving_physical_table == "DB1.RAW.accounts"
    assert {cte.name: cte.driving_relation for cte in parsed.ctes} == {
        "base": "DB1.RAW.accounts",
        "final": "base",
    }


def test_source_query_keeps_relations_and_drops_target_projection() -> None:
    parsed = parse_sql_document(CTE_QUERY)
    source_query = parsed.source_query_sql or ""

    assert source_query.startswith("WITH base AS")
    assert "SELECT * FROM final AS f LEFT JOIN DB2.REF.lookup AS l" in source_query
    assert "WHERE f.id > 1" in source_query
    for removed in ("UPPER(f.name)", "GROUP BY", "QUALIFY", "ORDER BY 1", "COUNT("):
        assert removed not in source_query.split("SELECT * FROM final")[-1]
    # Full mapping SQL remains available for the Mapping page.
    assert "UPPER(f.name)" in (parsed.preview_sql or "")


def test_outer_clause_evidence_is_exposed_for_workspace_rewrite() -> None:
    parsed = parse_sql_document(CTE_QUERY)

    assert parsed.outer_relation_aliases["F"] == "final"
    assert parsed.outer_relation_aliases["L"] == "DB2.REF.lookup"
    assert parsed.outer_where_sql == "f.id > 1"
    assert parsed.outer_group_by_sql == "1, 2"
    assert parsed.outer_order_by_sql == "1"


def test_joins_are_scoped_and_keys_are_oriented() -> None:
    parsed = parse_sql_document(CTE_QUERY)
    joins = {join.scope: join for join in parsed.join_patterns}

    outer = joins["outer"]
    assert outer.left_table == "final"
    assert outer.right_table == "DB2.REF.lookup"
    assert outer.key_pairs == [
        {"left_table": "final", "left_column": "id", "right_table": "DB2.REF.lookup", "right_column": "id"}
    ]

    base = joins["base"]
    assert base.left_table == "DB1.RAW.accounts"
    assert base.right_table == "DB1.RAW.owners"
    # ON b.account_id = a.id is written right-to-left; pairs are reoriented.
    assert base.key_pairs == [
        {"left_table": "DB1.RAW.accounts", "left_column": "id", "right_table": "DB1.RAW.owners", "right_column": "account_id"},
        {"left_table": "DB1.RAW.accounts", "left_column": "region", "right_table": "DB1.RAW.owners", "right_column": "region"},
    ]


def test_insert_with_cte_reports_physical_driving_table() -> None:
    parsed = parse_sql_document(
        """
        INSERT INTO CURATED.CUSTOMER_DIM (CUSTOMER_ID)
        WITH normalized AS (SELECT CUSTOMER_ID FROM RAW.CUSTOMERS)
        SELECT CUSTOMER_ID FROM normalized
        """
    )

    assert parsed.driving_relation == "normalized"
    assert parsed.driving_physical_table == "RAW.CUSTOMERS"
    assert "WITH normalized AS" in (parsed.source_query_sql or "")


def test_union_uses_first_branch_for_driving_relation() -> None:
    parsed = parse_sql_document(
        "SELECT ID FROM DB.S.A UNION ALL SELECT ID FROM DB.S.B"
    )

    assert parsed.driving_relation == "DB.S.A"
    assert parsed.driving_physical_table == "DB.S.A"


def test_inline_notes_driver_and_scoped_lineage_follow_from_before_join():
    parsed = parse_sql_document('''SELECT Core.Legacy_Id__c, Core.Title__c
        FROM (SELECT n.ID AS Legacy_Id__c, n.TITLE AS Title__c FROM D.S.NOTES n) Core
        LEFT JOIN D.S.LINK link ON link.ID = Core.Legacy_Id__c''')
    assert parsed.driving_relation == 'Core'
    assert parsed.driving_physical_table == 'D.S.NOTES'
    assert [row.physical_source_columns for row in parsed.column_mappings] == [['D.S.NOTES.ID'], ['D.S.NOTES.TITLE']]
    assert all(not row.unresolved_references for row in parsed.column_mappings)


def test_alias_dependencies_inside_window_expressions_keep_known_lineage():
    parsed = parse_sql_document('''SELECT a.ID AS LEGACY_ID, a.REVISION AS VERSION_NO,
       CONCAT(LEGACY_ID, ROW_NUMBER() OVER (PARTITION BY LEGACY_ID ORDER BY VERSION_NO)) AS LEGACY_KEY
       FROM D.S.AGREEMENTS a''')
    mapping = next(row for row in parsed.column_mappings if row.target_alias == 'LEGACY_KEY')
    assert set(mapping.physical_source_columns) == {'D.S.AGREEMENTS.ID', 'D.S.AGREEMENTS.REVISION'}
    assert 'ROW_NUMBER()' in mapping.transformation


def test_source_preview_keeps_computed_output_filters_after_dropping_projection():
    sql = """
    WITH cte AS (SELECT ID, DATE FROM DB.SRC.NOTES),
    cte_household AS (SELECT ID, TARGET_CRM_ACCOUNT_ID FROM DB.SRC.ACCOUNTS)
    SELECT CASE WHEN cte_household.ID IS NOT NULL THEN cte_household.TARGET_CRM_ACCOUNT_ID END AS "Household__c",
           cte.DATE
    FROM cte LEFT JOIN cte_household ON cte.ID = cte_household.ID
    WHERE NOT "Household__c" IS NULL AND EXISTS (
        SELECT 1 FROM DB.SRC.REVIEW WHERE "Household__c" IS NULL
    )
    ORDER BY "Household__c"
    """
    parsed = parse_sql_document(sql)
    assert 'AS "Household__c"' in parsed.preview_sql
    assert 'THEN cte_household.TARGET_CRM_ACCOUNT_ID' in parsed.outer_where_sql
    assert 'THEN cte_household.TARGET_CRM_ACCOUNT_ID' in parsed.outer_order_by_sql
    assert parsed.outer_where_sql.count('"Household__c"') == 1
    assert 'SELECT * FROM cte LEFT JOIN' in parsed.source_query_sql
    assert 'THEN cte_household.TARGET_CRM_ACCOUNT_ID' in parsed.source_query_sql


def test_source_preview_does_not_replace_a_known_cte_input_with_output_alias():
    sql = 'WITH cte AS (SELECT ID, HOUSEHOLD FROM DB.SRC.NOTES) SELECT cte.ID AS HOUSEHOLD FROM cte WHERE HOUSEHOLD IS NOT NULL'
    assert parse_sql_document(sql).outer_where_sql == "NOT HOUSEHOLD IS NULL"


def test_unknown_physical_and_wildcard_inputs_keep_original_projection_and_predicate():
    for source in (
        "FROM D.S.T AS t",
        "FROM (SELECT * FROM D.S.T) AS t",
        "FROM (SELECT x.* FROM D.S.T AS x) AS t",
        "FROM src",
    ):
        prefix = "WITH src AS (SELECT * FROM D.S.T) " if source == "FROM src" else ""
        parsed = parse_sql_document(
            f"{prefix}SELECT 'replacement' AS STATUS {source} WHERE STATUS = 'active'"
        )
        assert parsed.outer_where_sql == "STATUS = 'active'"
        assert parsed.source_query_sql == parsed.preview_sql
        assert "'replacement' AS STATUS" in parsed.source_query_sql
        assert parsed.to_dict()["source_clause_diagnostics"] == ["WHERE: STATUS"]


def test_qualified_physical_filter_can_be_rendered_as_source_sql():
    parsed = parse_sql_document(
        "SELECT 'replacement' AS STATUS FROM D.S.T AS t WHERE t.STATUS = 'active'"
    )
    assert parsed.outer_where_sql == "t.STATUS = 'active'"
    assert parsed.source_query_sql == "SELECT * FROM D.S.T AS t WHERE t.STATUS = 'active'"
    assert parsed.source_clause_diagnostics == []


def test_join_with_unknown_input_cannot_prove_absence_of_alias_collision():
    parsed = parse_sql_document(
        "WITH notes AS (SELECT ID FROM D.S.NOTES) "
        "SELECT n.ID AS STATUS FROM notes n JOIN D.S.T t ON n.ID = t.ID "
        "WHERE STATUS IS NOT NULL"
    )
    assert parsed.source_clause_diagnostics == ["WHERE: STATUS"]
    assert parsed.source_query_sql == parsed.preview_sql


def test_cte_output_list_takes_precedence_over_names_in_cte_body():
    parsed = parse_sql_document(
        "WITH notes(STATUS) AS (SELECT ID FROM D.S.NOTES) "
        "SELECT 'replacement' AS STATUS FROM notes WHERE STATUS = 'active'"
    )
    assert parsed.outer_where_sql == "STATUS = 'active'"
    assert "SELECT * FROM notes WHERE STATUS = 'active'" in parsed.source_query_sql
    assert parsed.source_clause_diagnostics == []


def test_group_by_unknown_input_preserves_name_while_order_by_uses_projection_alias():
    parsed = parse_sql_document(
        "SELECT -t.ID AS STATUS FROM D.S.T t GROUP BY STATUS, t.ID ORDER BY STATUS DESC"
    )
    assert parsed.outer_group_by_sql == "STATUS, t.ID"
    assert parsed.outer_order_by_sql.startswith("(-t.ID) DESC")
    assert parsed.source_clause_diagnostics == ["GROUP BY: STATUS"]
    assert parsed.source_query_sql == parsed.preview_sql

    ordered = parse_sql_document("SELECT -t.ID AS STATUS FROM D.S.T t ORDER BY STATUS")
    assert ordered.outer_order_by_sql == "(-t.ID)"
    assert ordered.source_clause_diagnostics == []


def test_quoted_outputs_are_case_sensitive_and_duplicate_aliases_need_review():
    parsed = parse_sql_document(
        'WITH notes AS (SELECT ID, STATUS FROM D.S.NOTES) '
        'SELECT n.ID AS "Status" FROM notes n WHERE "Status" > 0 AND STATUS = \'active\''
    )
    assert parsed.outer_where_sql == "(n.ID) > 0 AND STATUS = 'active'"
    assert parsed.source_clause_diagnostics == []

    duplicate = parse_sql_document(
        'WITH notes AS (SELECT ID FROM D.S.NOTES) '
        'SELECT n.ID AS "Status", -n.ID AS "Status" FROM notes n '
        'WHERE "Status" > 0 ORDER BY "Status"'
    )
    assert duplicate.source_clause_diagnostics == ['WHERE: "Status"', 'ORDER BY: "Status"']
    assert duplicate.source_query_sql == duplicate.preview_sql


def test_wildcard_cte_can_reuse_a_complete_upstream_projection():
    parsed = parse_sql_document(
        'WITH source AS (SELECT ID FROM D.S.NOTES), wrapper AS (SELECT s.* FROM source s) '
        'SELECT w.ID AS "Household__c" FROM wrapper w WHERE "Household__c" > 0'
    )
    assert parsed.outer_where_sql == "(w.ID) > 0"
    assert "SELECT * FROM wrapper AS w WHERE (w.ID) > 0" in parsed.source_query_sql
    assert parsed.source_clause_diagnostics == []
