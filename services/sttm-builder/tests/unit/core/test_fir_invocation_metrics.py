"""SQL bridge and native metrics contracts; no live Scripting compilation."""
import re

import pytest
from sqlglot import exp, parse_one

from test_fir_outcome_lifecycle import NATIVE, PROCEDURES, database, evidence, outcome, translated


@pytest.mark.parametrize('metrics', [{}, {'patterns_enriched': 0}, {'patterns_enriched': 507, 'patterns_promoted': 507}])
def test_requested_or_agent_reported_counts_are_not_persisted_outcomes(database, metrics):
    bridge = (PROCEDURES / 'sp-fir-invoke-agent.sql').read_text()
    assert 'LANGUAGE SQL' in bridge and 'EXECUTE AS CALLER' in bridge
    body = bridge.split('$$')[1]
    # Exercise the exact delegation contract, not the removed Python implementation.
    call = re.search(r'CALL\s+(\S+)\(:([A-Z_]+)\)\s+INTO\s+:(\w+);', body)
    assert call and call.groups() == ('__STTM_METADATA_NAMESPACE__.SP_FIR_RUN_AGENT_NATIVE', 'TASK_PAYLOAD', 'result')
    assert re.search(r'RETURN\s+result;', body)
    assert len(re.findall(r'\bCALL\b', body)) == 1
    assert not re.search(r'\b(INSERT|UPDATE|MERGE|DATA_AGENT_RUN)\b', body)
    payload = {'processing_options': {'target_row_count': 507}, 'metrics': metrics}
    calls = []
    def native(name, argument):
        calls.append((name, argument))
        evidence(database)
        count = 'SELECT COUNT(DISTINCT FIR_RECORD_ID)' + NATIVE.split('SELECT COUNT(DISTINCT FIR_RECORD_ID)', 1)[1].split(';', 1)[0]
        count = count.replace('INTO :v_proven_count', '')
        assert database.execute(translated(count, v_run_id='run')).fetchone()[0] == 0
        outcome(database)
        return {'verified': database.execute(translated(count, v_run_id='run')).fetchone()[0]}
    variables = {call[3]: native(call[1], payload)}
    assert variables['result'] == {'verified': 1} and calls[0][1] is payload
    statement = 'INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OBSERVABILITY' + NATIVE.split('INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OBSERVABILITY', 1)[1].split('\n    -- Remove even', 1)[0]
    tree = parse_one(statement, read='snowflake')
    values = dict(zip([column.name for column in tree.this.expressions], tree.expression.expressions))
    assert 'target_row_count' in values['TARGET_ROW_COUNT'].sql().lower()
    for name in ('PATTERNS_EXTRACTED', 'PATTERNS_ENRICHED', 'PATTERNS_REJECTED', 'PATTERNS_PROMOTED'):
        assert name not in values or isinstance(values[name], exp.Null)
    assert not any(column.name.lower() == 'metrics' for column in tree.find_all(exp.Column))
    assert 'persisted_outcomes_verified' in values['RESULT_VALIDATION_STATUS'].sql()
    assert ':v_status' in values['RESULT_VALIDATION_STATUS'].sql(dialect='snowflake')
