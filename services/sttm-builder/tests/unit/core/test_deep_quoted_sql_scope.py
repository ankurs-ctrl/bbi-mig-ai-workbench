import pytest
from app.core.sql_execution_guard import validate_relations


def test_quoted_case_is_not_an_authorization_alias_for_another_object():
    allowed={'"CaseDb"."Mixed.Schema"."Loan"'}
    assert validate_relations('SELECT * FROM "CaseDb"."Mixed.Schema"."Loan" s',allowed)==['"CaseDb"."Mixed.Schema"."Loan"']
    with pytest.raises(PermissionError):
        validate_relations('SELECT * FROM "CASEDB"."MIXED.SCHEMA"."LOAN"',allowed)


def test_equivalent_quoted_uppercase_names_share_exact_scope():
    assert validate_relations('SELECT * FROM "DB"."SC"."LOAN"',{'DB.SC.LOAN'})==['DB.SC.LOAN']
