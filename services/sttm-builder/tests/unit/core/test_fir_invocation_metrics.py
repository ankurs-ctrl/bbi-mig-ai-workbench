import json
from pathlib import Path
import sys
import time
from types import ModuleType
from unittest.mock import Mock

import pytest
from sqlglot import exp, parse_one


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setitem(sys.modules, "_snowflake", ModuleType("_snowflake"))
    path = Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/procedures/sp-fir-invoke-agent.sql"
    source = path.read_text(encoding="utf-8").split("$$", 2)[1]
    namespace = {}
    exec(compile(source, str(path), "exec"), namespace)
    return namespace


@pytest.mark.parametrize("metrics", [{}, {"patterns_enriched": 0}, {"patterns_enriched": 507, "patterns_promoted": 507}])
def test_requested_or_agent_reported_counts_are_not_persisted_outcomes(handler, metrics):
    session = Mock()
    handler["_observability_complete"](
        session, "D.S", "run", {"processing_options": {"target_row_count": 507}},
        {"sql_asset_id": "asset"}, {"status": "success", "agent_invoked": True, "agent_response": {"metrics": metrics}},
        time.monotonic(),
    )
    session.sql.assert_called_once()
    tree = parse_one(session.sql.call_args.args[0], read="snowflake")
    insert = next(tree.find_all(exp.Insert))
    values = dict(zip([column.name for column in insert.this.expressions], insert.expression.expressions))
    assert values["TARGET_ROW_COUNT"].this == "507"
    for name in ("PATTERNS_EXTRACTED", "PATTERNS_ENRICHED", "PATTERNS_REJECTED", "PATTERNS_PROMOTED"):
        assert isinstance(values[name], exp.Null)
    assert values["RESULT_VALIDATION_STATUS"].this == "agent_response_unverified"
    metadata = json.loads(values["METADATA"].this.this)
    assert metadata["agent_reported_metrics"] == metrics
    assert metadata["pattern_counts_status"] == "not_verified_from_persistence"