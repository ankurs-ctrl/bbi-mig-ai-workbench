"""Guidance records supply meaning, never executable source identities."""
from sqlglot import exp, parse_one


def guidance_record(text):
    text = str(text or '')
    literals = []
    try:
        tree = parse_one(text, read='snowflake')
        literals = [node.sql(dialect='snowflake') for node in tree.find_all(exp.Literal)]
    except Exception:
        pass
    return {'record_id': 'guidance:current', 'kind': 'NONEXECUTABLE',
            'text': text, 'sql_literals': literals,
            'source_eligibility': False}
