from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core.mapping_search import MappingSearchService
from app.core.snowflake_search import SearchUnavailableError, search_service


def test_custom_oauth_search_matches_verified_live_caller_contract(monkeypatch):
    from app.core import snowflake_search
    session = SimpleNamespace(_workbench_search_context={"host": "public.snowflakecomputing.com",
        "token": "caller-token", "role": "CALLER"})
    monkeypatch.setattr(snowflake_search.SnowflakeClient, "get_rest_session_context",
        lambda _: (_ for _ in ()).throw(AssertionError("must not use connector token")))
    client = MagicMock()
    client.post.return_value.status_code = 200
    client.post.return_value.json.return_value = {"results": [{"ID": "one"}]}
    monkeypatch.setattr(snowflake_search, "_shared_http_client", lambda _: client)
    assert search_service(session, "D.S.SVC", query="x", columns=["ID"], filters={}) == [{"ID": "one"}]
    assert client.post.call_args.args[0].startswith("https://public.snowflakecomputing.com/")
    headers = client.post.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer caller-token"
    assert headers["X-Snowflake-Role"] == "CALLER"
    assert headers["X-Snowflake-Authorization-Token-Type"] == "OAUTH"
    session._workbench_search_context["token"] = ""
    with pytest.raises(SearchUnavailableError, match="incomplete"):
        search_service(session, "D.S.SVC", query="x", columns=["ID"], filters={})


def test_transport_filters_before_top_k_and_does_not_use_sql(monkeypatch):
    from app.core import snowflake_search
    monkeypatch.setattr(snowflake_search.SnowflakeClient, "get_rest_session_context",
                        lambda self: SimpleNamespace(host="example.snowflakecomputing.com", token="test"))
    client = MagicMock()
    client.post.return_value.status_code = 200
    client.post.return_value.json.return_value = {"results": [{"ID": "one"}]}
    monkeypatch.setattr(snowflake_search, "_shared_http_client", lambda url: client)
    session = MagicMock()
    filters = {"@eq": {"PROJECT_ID": "1701"}}
    assert search_service(session, "DB.SCH.SVC", query="mail merge", columns=["ID"], filters=filters) == [{"ID": "one"}]
    assert client.post.call_args.kwargs["json"]["filter"] == filters
    session.sql.assert_not_called()
    client.post.return_value.status_code = 403
    with pytest.raises(SearchUnavailableError, match="403"):
        search_service(session, "DB.SCH.SVC", query="x", columns=["ID"], filters=filters)


def test_search_diagnostics_do_not_expose_response_context(monkeypatch):
    from app.core import snowflake_search
    monkeypatch.setattr(snowflake_search.SnowflakeClient, "get_rest_session_context",
                        lambda _: SimpleNamespace(host="example.snowflakecomputing.com", token="secret"))
    client = MagicMock()
    client.post.return_value.status_code = 400
    client.post.return_value.json.return_value = {
        "code": "390112", "requestId": "request-123", "message": "private SQL and secret"}
    monkeypatch.setattr(snowflake_search, "_shared_http_client", lambda _: client)
    with pytest.raises(SearchUnavailableError) as failure:
        search_service(MagicMock(), "DB.SCH.SVC", query="private", columns=["ID"], filters={})
    assert failure.value.diagnostics() == {"http_status": 400, "error_code": "390112", "request_id": "request-123", "category": "request_contract", "reason": "unclassified"}
    assert "private" not in str(failure.value)
    client.post.return_value.json.return_value = {"code": "private SQL", "requestId": "secret with spaces"}
    with pytest.raises(SearchUnavailableError) as failure:
        search_service(MagicMock(), "DB.SCH.SVC", query="private", columns=["ID"], filters={})
    assert failure.value.diagnostics() == {"http_status": 400, "category": "request_contract"}


@pytest.mark.parametrize("errors", [{"message": "secret"}, 123, "private", None])
def test_malformed_diagnostics_cannot_break_mapping_audit(errors):
    from app.core.automap_policy import retrieval_diagnostic_summary
    assert retrieval_diagnostic_summary({"status": "degraded", "errors": errors}) == {"status": "degraded"}


def test_captured_caller_404_is_not_empty_history_or_automatic_retry(monkeypatch):
    from app.core import snowflake_search
    monkeypatch.setattr(snowflake_search.SnowflakeClient, "get_rest_session_context",
        lambda _: SimpleNamespace(host="example.snowflakecomputing.com", token="private-token"))
    client = MagicMock()
    client.post.return_value.status_code = 404
    client.post.return_value.json.return_value = {"code": "390404", "request_id": "2850b542-0fcb-48f0-881e-2676455dcb39"}
    monkeypatch.setattr(snowflake_search, "_shared_http_client", lambda _: client)
    with pytest.raises(SearchUnavailableError) as failed:
        search_service(MagicMock(), "DB.S.SVC", query="health", columns=["ID"], filters={})
    assert failed.value.diagnostics()["category"] == "endpoint_or_service_not_found"
    assert failed.value.error_code == "390404"
    assert client.post.call_count == 1
    assert "private-token" not in str(failed.value)


def test_authoritative_lifecycle_and_scope_rechecked():
    eligible = MappingSearchService._eligible
    recipe = {"PATTERN_ID": "p", "SCOPE": "client", "PROJECT_ID": "old",
              "TARGET_TABLE": "DB.T.HOUSEHOLD", "VALIDATION_STATUS": "published"}
    assert eligible("recipe", recipe, "new", "map", "DB.T.HOUSEHOLD")
    assert eligible("recipe", {**recipe, "SCOPE": "project"}, "new", "map", "DB.T.HOUSEHOLD") is None
    assert eligible("recipe", {**recipe, "SUPERSEDED_BY": "p2"}, "new", "map", "DB.T.HOUSEHOLD") is None
    assert eligible("recipe", recipe, "new", "map", "DB.T.ALERTS") is None
    learning = {"PROJECT_ID": "new", "TRUST_STAGE": "validated", "ATTRIBUTES": {"expression": "NULL", "confidence": 0}}
    assert eligible("agent_learning", learning, "new", "map", "DB.T.HOUSEHOLD")["payload"]["confidence"] == 0
    assert eligible("agent_learning", {**learning, "TRUST_STAGE": "extracted"}, "new", "map", "DB.T.HOUSEHOLD") is None


def test_search_failure_distinct_from_no_match(monkeypatch):
    from app.core import mapping_search
    def fail(*args, **kwargs):
        raise SearchUnavailableError("Unavailable")
    monkeypatch.setattr(mapping_search, "search_service", fail)
    settings = SimpleNamespace(automap_recipe_search_service="RECIPES", automap_column_search_service="",
                               qualify_metadata_object_name=lambda name: f"DB.SCH.{name}")
    result = MappingSearchService(MagicMock(), settings).discover(
        project_id="p", sttm_id="m", target_table="DB.T.HOUSEHOLD", target_columns=["NAME", "CITY"], source_tables=[])
    assert result["diagnostics"]["status"] == "degraded"
    assert result["diagnostics"]["query_count"] == 2
    assert result["evidence"] == []


@pytest.mark.parametrize("scope", ["client", "source_system", "target_standard"])
def test_shared_recipe_discovery_returns_ids_for_applicability_check(monkeypatch, scope):
    from app.core import mapping_search
    settings = SimpleNamespace(automap_recipe_search_service="RECIPES", automap_column_search_service="",
                               qualify_metadata_object_name=lambda name: f"DB.SCH.{name}")
    calls = []
    def search(session, service, **kwargs):
        calls.append(kwargs)
        return [{"PATTERN_ID": "recipe"}] if service.endswith("RECIPES") else []
    monkeypatch.setattr(mapping_search, "search_service", search)
    session = MagicMock()
    row = {"PATTERN_ID": "recipe", "SCOPE": scope, "PROJECT_ID": "another-project",
           "TARGET_TABLE": "DB.T.HOUSEHOLD", "VALIDATION_STATUS": "published",
           "PATTERN_PAYLOAD": {"mapping_recipe": {"expression": "private expression"}}}
    session.sql.return_value.collect.return_value = [SimpleNamespace(as_dict=lambda: row)]
    result = MappingSearchService(session, settings).discover(project_id="current", sttm_id="mapping",
        target_table="DB.T.HOUSEHOLD", target_columns=["NAME"], source_tables=[])
    shared_scopes = calls[0]["filters"]["@and"][2]["@or"][0]["@or"]
    assert {item["@eq"]["SCOPE"] for item in shared_scopes} == {"client", "source_system", "target_standard"}
    assert result["diagnostics"]["hydrated_ids"] == ["recipe"]
    assert result["evidence"][0]["requires_applicability_check"] is True
    assert "payload" not in result["evidence"][0]
    assert MappingSearchService._eligible("recipe", {**row, "SCOPE": "project"}, "current", "mapping", "DB.T.HOUSEHOLD") is None
    assert MappingSearchService._eligible("recipe", {**row, "SCOPE": "mapping", "STTM_ID": "other"}, "current", "mapping", "DB.T.HOUSEHOLD") is None


def test_nonrecipe_search_query_cannot_assign_foreign_canonical_target(monkeypatch):
    from app.core import mapping_search
    settings = SimpleNamespace(automap_recipe_search_service="RECIPES", automap_column_search_service="",
                               qualify_metadata_object_name=lambda name: f"DB.SCH.{name}")
    monkeypatch.setattr(mapping_search, "search_service", lambda session, service, **kwargs:
        [{"KNOWLEDGE_ID": "foreign", "KNOWLEDGE_TYPE": "agent_learning"}] if service.endswith("CSS_FIR_KNOWLEDGE") else [])
    session = MagicMock()
    row = {"LEARNING_ID": "foreign", "PROJECT_ID": "current", "TRUST_STAGE": "validated",
           "AGENT_PAYLOAD": {"target_column": "OTHER", "expression": "wrong-source"}}
    session.sql.return_value.collect.return_value = [SimpleNamespace(as_dict=lambda: row)]
    result = MappingSearchService(session, settings).discover(project_id="current", sttm_id="mapping",
        target_table="DB.T.HOUSEHOLD", target_columns=["NAME"], source_tables=[])
    assert result["evidence"] == [] and result["diagnostics"]["rejected_ids"] == ["foreign"]