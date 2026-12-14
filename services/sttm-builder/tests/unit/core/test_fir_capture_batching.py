"""The capture collectors' per-row FIR 360 MERGEs are coalesced without changing semantics."""
import re
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[5] / "infra/snowflake/fir_system/procedures/sp-fir-collect-feedback.sql"


@pytest.fixture
def handler():
    source = PATH.read_text(encoding="utf-8").split("$$", 2)[1]
    namespace = {}
    exec(compile(source, str(PATH), "exec"), namespace)
    return namespace


class Recorder:
    def __init__(self, rows=None):
        self.calls, self.rows = [], rows or {}

    def sql(self, query, params=None):
        self.calls.append((query, params))
        rows = next((value for key, value in self.rows.items() if key in query), [])
        return type("Q", (), {"collect": lambda _self: rows})()


def templates():
    text = PATH.read_text(encoding="utf-8")
    return re.findall(r'"""\s*(MERGE INTO __STTM_METADATA_NAMESPACE__\.TBL_AGENT_FIR_360 target.*?)"""', text, re.S)


def test_every_fir_360_template_is_batchable(handler):
    found = templates()
    assert len(found) == 9
    assert all(handler["_FIR_360_MERGE"].match(query) for query in found)


@pytest.mark.parametrize("index", range(9))
def test_batched_merge_keeps_binds_order_and_first_row_wins(handler, index):
    query = templates()[index]
    width = query.split("VALUES", 1)[1].count("?") + 1
    recorder = Recorder()
    batch = handler["_BatchedFir360Session"](recorder, batch_size=100)
    rows = [[f"key{n % 2}", *[f"v{n}_{i}" for i in range(width - 1)]] for n in range(3)]
    for row in rows:
        assert batch.sql(query, row).collect() == []
    assert recorder.calls == []  # buffered, no per-row round trips
    batch.sql("SELECT 1").collect()  # any other statement flushes first
    merged, params = recorder.calls[0]
    assert recorder.calls[1] == ("SELECT 1", None)
    assert merged.count("?") == len(params) == 3 * (width + 1)
    assert params[0] == 0 and params[1:width + 1] == rows[0]
    assert "QUALIFY ROW_NUMBER() OVER (PARTITION BY FIR_RECORD_KEY ORDER BY RN) = 1" in merged
    assert "WHEN NOT MATCHED THEN INSERT (" in merged and "source.V0" in merged
    assert "?" not in merged.split("FROM VALUES", 1)[0]


def test_batch_size_bounds_statement_and_different_templates_do_not_mix(handler):
    first, second = templates()[0], templates()[1]
    recorder = Recorder()
    batch = handler["_BatchedFir360Session"](recorder, batch_size=2)
    width = lambda query: query.split("VALUES", 1)[1].count("?") + 1
    for n in range(3):
        batch.sql(first, [f"a{n}"] + ["x"] * (width(first) - 1))
    batch.sql(second, ["b"] + ["y"] * (width(second) - 1))
    batch.flush()
    assert len(recorder.calls) == 3  # 2 rows, 1 row, then the other template
    assert all(call[0].startswith("MERGE INTO") for call in recorder.calls)


def test_collect_feedback_flushes_each_collector_before_draining(handler):
    rows = {"STM_FIR_STTM_ATTRIBUTES\n            WHERE": [
        {"ATTRIBUTE_ID": n, "STTM_ID": 1, "ATTRIBUTE_NAME": "T", "SOURCE_COLUMN": "S", "TRANSFORMATION_LOGIC": None,
         "DESCRIPTION": None, "CALCULATION": None, "LAST_MODIFIED_BY": "u", "CREATED_DATETIME": None,
         "LAST_MODIFIED_DATETIME": None, "METADATA$ACTION": "INSERT", "METADATA$ISUPDATE": False} for n in range(250)]}
    recorder = Recorder(rows)
    result = handler["collect_feedback"](recorder)
    assert result["errors"] == [] and result["collected_by_source"]["mapping_feedback"] == 250
    statements = [query for query, _ in recorder.calls]
    merges = [query for query in statements if query.startswith("MERGE INTO") and "FROM VALUES" in query]
    assert len(merges) == 3  # 100 + 100 + 50 rows instead of 250 round trips
    drain = next(i for i, query in enumerate(statements) if "'STM_FIR_STTM_ATTRIBUTES', CURRENT_TIMESTAMP()" in query)
    assert max(i for i, query in enumerate(statements) if query in merges) < drain
    assert statements[0] == "BEGIN TRANSACTION" and statements[-1] == "COMMIT"
