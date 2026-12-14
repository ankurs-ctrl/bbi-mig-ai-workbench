from copy import deepcopy

import pytest

from app.core.automap_retrieval import encoded, factor_exact_text_lines
from scripts.automap_message_sizes import expand_packet


@pytest.mark.parametrize("text", [
    "SELECT 'WHERE x, LEFT JOIN y; UNION\nnext' AS \"Group BY\" FROM D.S.A LEFT OUTER JOIN D.S.B ON A.ID=B.ID WHERE A.ID>0;\r\n",
    'SELECT "Case,Name", \'O\'\'Brien WHERE GROUP BY\' FROM A QUALIFY ROW_NUMBER() OVER (ORDER BY ID)=1\n',
    "Prose says WHERE and ORDER BY, preserves trailing comma, and whitespace\t \n",
    "literal prefix \\ path / CRLF\r\nRIGHT JOIN quoted; trailing tabs\t ",
])
def test_clause_and_literal_segmentation_is_exactly_reversible(text):
    repeated = text * 20
    original = {"first": repeated + "unique one", "second": repeated + "unique two",
                "rows": [{"rule": repeated + "third"}], "false": False, "null": None}
    saved = deepcopy(original)
    result = factor_exact_text_lines(original)
    assert expand_packet(result) == original == saved
    assert len(encoded(result)) <= len(encoded(original))


def test_reserved_text_encoding_fields_never_interpreted_as_new_references():
    original = {"literal": {"$exact_text": ["untrusted"]}, "first": "x" * 1000, "second": "x" * 1000}
    assert factor_exact_text_lines(original) == original