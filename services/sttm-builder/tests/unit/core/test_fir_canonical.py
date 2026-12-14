from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.fir_canonical import canonical_key, consolidation_inventory
from app.core.target_mapping_patterns import TargetMappingPatternService
from tests.unit.core.test_target_mapping_patterns import _service


def pattern():
    return _service().extract_document_patterns(asset_id="one", project_id="p", evidence_class="validated_mapping",
        base_confidence=.9, parsed_document={"target_table": "D.S.T", "source_tables": ["D.S.A"],
        "column_mappings": [{"target_alias": "NAME", "source_columns": ['D.S.A."Name"'],
                             "transformation": 'COALESCE(a."Name", \'Unknown\')'}]})[0]


def test_equivalence_preserves_quoted_sql_scope_and_population():
    original = pattern().model_dump(mode="json")
    original["validation_status"] = "validated"
    repeated = {**original, "pattern_id": "another", "business_rationale": "Repeated description", "updated_at": "later"}
    assert canonical_key(original) == canonical_key(repeated)
    for change in ({"scope": "project"}, {"mapping_recipe": {**original["mapping_recipe"], "expression": 'COALESCE(a."NAME", \'Unknown\')'}},
                   {"query_shaping_dependencies": [{"filter": "active = TRUE"}]},
                   {"source_system_profile": {"source_tables": ["OTHER.S.A"]}}):
        assert canonical_key({**original, **change}) != canonical_key(original)
    inventory = consolidation_inventory([original, repeated, {**original, "pattern_id": "draft", "validation_status": "extracted"}])
    assert inventory["mergeable_family_count"] == 1 and inventory["excluded_ids"] == ["draft"]


def test_archive_before_merge_in_transaction_and_failure_rolls_back():
    from app.core.config import Settings
    statements = []
    def execute(sql, params=None):
        statements.append((sql.strip(), params))
        if sql.strip().startswith("MERGE INTO") and "TBL_FIR_TARGET_MAPPING_PATTERNS target" in sql:
            raise RuntimeError("merge failed")
        return SimpleNamespace(collect=lambda: [])
    service = TargetMappingPatternService(SimpleNamespace(sql=execute), Settings(fir_canonical_history_v1=True))
    with pytest.raises(RuntimeError, match="merge failed"):
        service.upsert_patterns([pattern()])
    assert statements[0][0] == "BEGIN TRANSACTION" and statements[-1][0] == "ROLLBACK"
    archive = [sql for sql, _ in statements if "MERGE INTO" in sql and "TBL_FIR_PATTERN_HISTORY" in sql]
    assert len(archive) == 2 and "'observation'" in archive[0] and "'version'" in archive[1]
    assert all(params for sql, params in statements if "PARSE_JSON(?)" in sql)
    assert "COMMIT" not in [sql for sql, _ in statements]


def test_revoked_observation_fails_before_archive_or_canonical_write():
    from app.core.config import Settings
    session = SimpleNamespace(sql=Mock())
    session.sql.return_value.collect.side_effect = [[], [SimpleNamespace(as_dict=lambda: {"PATTERN_ID": "revoked"})], []]
    service = TargetMappingPatternService(session, Settings(fir_canonical_history_v1=True))
    with pytest.raises(ValueError, match="reactivate"):
        service.upsert_patterns([pattern()])
    statements = [call.args[0] for call in session.sql.call_args_list]
    assert len(statements) == 3 and statements[-1] == "ROLLBACK"


def test_generated_archive_and_merge_statements_parse_and_use_exact_scope():
    from sqlglot import parse_one
    from app.core.config import Settings
    statements = []
    session = SimpleNamespace(sql=lambda sql, **kwargs: statements.append(sql) or SimpleNamespace(collect=lambda: []))
    service = TargetMappingPatternService(session, Settings(fir_canonical_history_v1=True))
    value = pattern()
    service._archive_pattern_rows([{"pattern_id": value.pattern_id, "reuse_key": "exact", "content_hash": value.content_hash,
                                  "support_key": "asset:one", "payload": value.model_dump(mode="json")}])
    merge = service._merge_patterns_sql("[]")
    for sql in [*statements, merge]:
        assert parse_one(sql, read="snowflake") is not None
    assert "target.TARGET_COLUMN = source.TARGET_COLUMN" in merge
    assert "target.STATUS = 'active' AND target.SUPERSEDED_BY IS NULL" in merge
    assert "source.VALIDATION_STATUS IN ('accepted', 'validated', 'published')" in merge


def test_history_reads_bind_ids_and_never_return_unrequested_rows():
    from app.core.config import Settings
    session = SimpleNamespace(sql=Mock(return_value=SimpleNamespace(collect=lambda: [
        SimpleNamespace(as_dict=lambda: {"HISTORY_ID": "one", "PAYLOAD": {"sql": "exact"}}),
        SimpleNamespace(as_dict=lambda: {"HISTORY_ID": "foreign"})])))
    service = TargetMappingPatternService(session, Settings())
    assert service.read_pattern_history(history_ids=["one"]) == [{"HISTORY_ID": "one", "PAYLOAD": {"sql": "exact"}}]
    assert session.sql.call_args.kwargs["params"] == ["one"]


@pytest.mark.parametrize("history", [False, True])
def test_payload_lifecycle_matches_relational_update_and_revoked_rows_are_not_reinserted(history):
    from app.core.config import Settings
    from sqlglot import exp, parse_one
    service = TargetMappingPatternService(Mock(), Settings(fir_canonical_history_v1=history))
    sql = service._merge_patterns_sql("[]")
    tree = parse_one(sql, read="snowflake")
    update = next(tree.find_all(exp.Update))
    changes = {entry.this.name: entry.expression for entry in update.expressions}
    lifecycle = changes["VALIDATION_STATUS"]
    assert any(case == lifecycle for case in changes["PATTERN_PAYLOAD"].find_all(exp.Case))
    assert "explicit_user_correction" not in lifecycle.sql()
    assert "target.STATUS" not in tree.args["on"].sql()
    assert "target.SCOPE = source.SCOPE" in sql
    assert "WHEN MATCHED AND target.STATUS = 'active' AND target.SUPERSEDED_BY IS NULL" in sql