from app.core.agent_learning_service import AgentLearningService


class _Row:
    def __getitem__(self, index):
        return "lrn_existing"


class _Collectable:
    def __init__(self, rows=None):
        self._rows = rows or []

    def collect(self):
        return self._rows


class _Session:
    def __init__(self):
        self.statements = []
        self.procedure_calls = 0
        self.parameters = []

    def sql(self, statement, params=None):
        self.statements.append(statement)
        self.parameters.append(params)
        if "CALL " in statement:
            self.procedure_calls += 1
            raise RuntimeError(
                "Unknown user-defined function DB.SCHEMA.SP_RECORD_AGENT_LEARNING"
            )
        if "SELECT LEARNING_ID" in statement:
            return _Collectable([_Row()])
        return _Collectable()


class _Settings:
    snowflake_database = "DB"
    snowflake_schema = "SCHEMA"


def test_missing_record_procedure_is_cached_and_direct_merge_is_used():
    session = _Session()
    service = AgentLearningService(session, _Settings())

    first = service.record_learning(
        "SOURCE_MAPPING",
        "mapping_acceptance",
        "Accepted mapping",
        {"target_column": "CUSTOMER_ID"},
    )
    second = service.record_learning(
        "SOURCE_MAPPING",
        "mapping_acceptance",
        "Accepted mapping again",
        {"target_column": "CUSTOMER_NAME"},
    )

    assert first == "lrn_existing"
    assert second == "lrn_existing"
    assert session.procedure_calls == 1
    assert sum("MERGE INTO DB.SCHEMA.TBL_AGENT_LEARNINGS" in sql for sql in session.statements) == 2


def test_new_writer_persists_observation_instead_of_inventing_published_trust():
    session = _Session()
    service = AgentLearningService(session, _Settings())
    service.record_learning("SOURCE_MAPPING", "column_mapping", "Saved rule",
        {"target_column": "NAME", "outcome": "published"},
        entity_ids={"project_id": "p", "sttm_id": "m"}, strict=True)
    sql = next(sql for sql in session.statements if "MERGE INTO" in sql)
    index = next(index for index, sql in enumerate(session.statements) if "MERGE INTO" in sql)
    assert session.parameters[index][9] == "observation"
    assert "EVIDENCE_IDS" in sql and "SUPERSEDED_BY IS NULL" in sql


def test_revoked_or_missing_merge_result_never_returns_a_fabricated_learning_id():
    from unittest.mock import Mock
    import pytest
    session = Mock()
    session.sql.return_value.collect.return_value = []
    service = AgentLearningService(session, _Settings())
    with pytest.raises(ValueError, match="not persisted"):
        service.record_learning("SOURCE_MAPPING", "mapping_correction", "Saved correction",
                                {"target_column": "NAME"}, strict=True)
    assert "SUPERSEDED_BY IS NULL" in session.sql.call_args.args[0]


def test_learning_json_is_bound_without_sql_literal_corruption():
    import json
    session = _Session()
    service = AgentLearningService(session, _Settings())
    rule = "line one\nline two 'quoted' \\path $$ " + chr(233)
    service.record_learning("SOURCE_MAPPING", "column_mapping", rule,
                            {"rule": rule}, entity_ids={"sttm_id": "701"},
                            tags=[rule])
    calls = list(zip(session.statements, session.parameters))
    procedure, procedure_params = next(call for call in calls if "CALL " in call[0])
    merge, merge_params = next(call for call in calls if "MERGE INTO" in call[0])
    assert rule not in procedure and rule not in merge
    assert json.loads(procedure_params[3])["rule"] == rule
    assert json.loads(merge_params[8])["rule"] == rule
    assert json.loads(merge_params[11]) == [rule]
    assert merge_params[4] == rule
    assert "PARSE_JSON(?)" in merge
    assert merge.count("?") == len(merge_params)
    lookup, lookup_params = next(call for call in calls if "SELECT LEARNING_ID" in call[0])
    assert lookup.count("?") == len(lookup_params) == 1
