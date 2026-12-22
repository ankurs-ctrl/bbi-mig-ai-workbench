"""Firm-value placeholders are found in SQL code only; comments never open a string."""
from app.core.mapping_sql import MappingSqlService

VALUES = {"$PREFIX": "'ACME_'", "$OWNER": "'005X'"}
LATER_LITERALS = " , COALESCE(x, '') AS a, IFF(d IS NULL, 'Yes', 'No') AS b"


def test_apostrophe_in_block_comment_does_not_hide_later_placeholders():
    sql = ("SELECT CASE WHEN b = 20 THEN biz.name /* Business - Client's Employer */ END AS e"
           + LATER_LITERALS + ", $Prefix || s.id AS KEY_ID FROM s LEFT JOIN m ON $Prefix || 'X_' || s.x = m.y")
    resolved = MappingSqlService._substitute_placeholders(sql, VALUES)
    assert "$Prefix" not in resolved
    assert "'ACME_' || s.id" in resolved and "'ACME_' || 'X_' || s.x" in resolved
    assert {name.upper() for name in MappingSqlService._placeholders_in_sql(sql)} == {"$PREFIX"}


def test_apostrophe_in_line_comment_does_not_hide_later_placeholders():
    sql = "SELECT a -- it's the owner\n, COALESCE(x, '') AS b, COALESCE(u.ID, $Owner) AS OWNERID, 'z' AS z FROM s"
    assert "COALESCE(u.ID, '005X')" in MappingSqlService._substitute_placeholders(sql, VALUES)


def test_placeholders_written_inside_comments_are_left_alone():
    sql = "SELECT ''/* $Owner */ AS a, -- $Prefix\n $Prefix AS b"
    resolved = MappingSqlService._substitute_placeholders(sql, VALUES)
    assert "/* $Owner */" in resolved and "-- $Prefix" in resolved
    assert resolved.endswith("'ACME_' AS b")
    assert MappingSqlService._placeholders_in_sql(sql) == {"$Prefix"}


def test_literals_keep_their_existing_behaviour():
    sql = "SELECT '$Owner' AS a, 'email$email.com' AS b, 'it''s -- not a comment /* $Prefix */' AS c"
    resolved = MappingSqlService._substitute_placeholders(sql, VALUES)
    assert resolved.startswith("SELECT '005X' AS a, 'email$email.com' AS b")
    assert "'it''s -- not a comment /* $Prefix */' AS c" in resolved
