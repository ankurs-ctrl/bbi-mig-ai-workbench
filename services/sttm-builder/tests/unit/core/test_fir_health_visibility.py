from types import SimpleNamespace

from app.core.fir_pipeline_health import fir_pipeline_health


def test_retrieval_health_uses_caller_and_returns_no_content(monkeypatch):
    import app.api
    from app.routers import fir_learning
    from app.core import snowflake_search
    from unittest.mock import Mock
    session = object()
    monkeypatch.setattr(fir_learning, "_require_admin", lambda _: None)
    monkeypatch.setattr(fir_learning, "build_response_envelope", lambda **kwargs: kwargs["data"])
    search = Mock(return_value=[{"PATTERN_ID": "private-id"}])
    monkeypatch.setattr(snowflake_search, "search_service", search)
    settings = SimpleNamespace(automap_recipe_search_service="RECIPES", qualify_metadata_object_name=lambda name: f"DB.S.{name}")
    result = fir_learning.retrieval_health(object(), SimpleNamespace(session=session), settings)
    assert result["healthy"] is True
    assert "private-id" not in str(result)
    assert all(call.args[0] is session for call in search.call_args_list)


def test_failed_probe_inspects_exact_caller_metadata_without_exposing_token(monkeypatch):
    import app.api
    from app.routers import fir_learning
    from app.core import snowflake_search
    from app.core.snowflake import SnowflakeClient
    from unittest.mock import Mock
    monkeypatch.setattr(fir_learning, "_require_admin", lambda _: None)
    monkeypatch.setattr(fir_learning, "build_response_envelope", lambda **kwargs: kwargs["data"])
    monkeypatch.setattr(SnowflakeClient, "get_rest_session_context", lambda _: SimpleNamespace(host="account.snowflakecomputing.com", token="secret"))
    monkeypatch.setattr(snowflake_search, "search_service", Mock(side_effect=snowflake_search.SearchUnavailableError(
        "HTTP 404", http_status=404, error_code="390404", category="endpoint_or_service_not_found")))
    class Row(dict):
        def as_dict(self):
            return dict(self)
    session = Mock()
    session.sql.side_effect = lambda sql: SimpleNamespace(collect=lambda:
        [Row(ROLE_NAME="CALLER", USER_NAME="USER")] if "CURRENT_ROLE" in sql else
        [Row(service_query_url="account.snowflakecomputing.com/api/v2/service:query", serving_state="ACTIVE")])
    settings = SimpleNamespace(automap_recipe_search_service="RECIPES", qualify_metadata_object_name=lambda name: f"DB.S.{name}")
    result = fir_learning.retrieval_health(object(), SimpleNamespace(session=session), settings)
    assert result["caller"]["role"] == "CALLER"
    assert all(item["caller_visibility"] == "visible" for item in result["services"])
    assert not result["healthy"]
    assert "secret" not in str(result)
    assert all(call.args[0].startswith(("SELECT", "DESCRIBE")) for call in session.sql.call_args_list)


def test_retrieval_health_reports_effective_oauth_without_token(monkeypatch):
    import app.api
    from app.routers import fir_learning
    from app.core import snowflake_search
    from app.core.snowflake import SnowflakeClient
    from unittest.mock import Mock
    monkeypatch.setattr(fir_learning, "_require_admin", lambda _: None)
    monkeypatch.setattr(fir_learning, "build_response_envelope", lambda **kwargs: kwargs["data"])
    monkeypatch.setattr(SnowflakeClient, "get_rest_session_context", lambda _: SimpleNamespace(host="locator.snowflakecomputing.com"))
    monkeypatch.setattr(snowflake_search, "search_service", Mock(return_value=[]))
    session = Mock()
    session._workbench_search_context = {"host": "public.snowflakecomputing.com", "token": "private-oauth-token"}
    session.sql.return_value.collect.return_value = [{"ROLE_NAME": "CALLER", "USER_NAME": "USER"}]
    settings = SimpleNamespace(automap_recipe_search_service="RECIPES", qualify_metadata_object_name=lambda name: f"DB.S.{name}")
    result = fir_learning.retrieval_health(object(), SimpleNamespace(session=session), settings)
    assert result["caller"]["auth_mode"] == "caller_oauth"
    assert result["caller"]["search_host"] == "public.snowflakecomputing.com"
    assert "private-oauth-token" not in str(result)
    assert result["healthy"] is True


def test_empty_or_denied_inventory_is_unknown_not_healthy():
    settings = SimpleNamespace(
        qualify_metadata_object_name=lambda name: f"DB.S.{name}",
        snowflake_fir_learning_work_items_table="ITEMS",
    )
    session = SimpleNamespace(sql=lambda *args: SimpleNamespace(collect=lambda: []))
    result = fir_pipeline_health(session, settings)
    assert result["healthy"] is None
    assert result["visibility"] == "unknown"
    assert result["unavailable_checks"] == ["streams", "tasks", "work_items"]


def test_started_tasks_do_not_hide_dead_letters():
    settings = SimpleNamespace(
        qualify_metadata_object_name=lambda name: f"DB.S.{name}",
        snowflake_fir_learning_work_items_table="ITEMS",
    )
    def sql(query):
        result = [{"name": "stream", "stale": False}] if "SHOW STREAMS" in query else (
            [{"name": "task", "state": "started"}] if "SHOW TASKS" in query else
            [{"DEAD_LETTER_COUNT": 2, "EXPIRED_LEASE_COUNT": 0, "PENDING_COUNT": 4}]
        )
        return SimpleNamespace(collect=lambda: result)
    result = fir_pipeline_health(SimpleNamespace(sql=sql), settings)
    assert result["healthy"] is False
    assert result["queue"]["DEAD_LETTER_COUNT"] == 2


def test_old_pending_queue_is_unhealthy_even_without_dead_letters():
    settings = SimpleNamespace(qualify_metadata_object_name=lambda name: f"DB.S.{name}",
                               snowflake_fir_learning_work_items_table="ITEMS")
    def sql(query):
        rows = [{"name": "stream", "stale": False}] if "SHOW STREAMS" in query else (
            [{"name": "task", "state": "started"}] if "SHOW TASKS" in query else
            [{"PENDING_COUNT": 4, "RUNNING_COUNT": 0, "OLDEST_PENDING_SECONDS": 3600}]
            if "AS PENDING_COUNT" in query else [])
        return SimpleNamespace(collect=lambda: rows)
    result = fir_pipeline_health(SimpleNamespace(sql=sql), settings)
    assert result["healthy"] is False
    assert result["queue_stalled"] is True


def test_known_failure_remains_unhealthy_when_other_visibility_is_denied():
    settings = SimpleNamespace(qualify_metadata_object_name=lambda name: f"DB.S.{name}",
                               snowflake_fir_learning_work_items_table="ITEMS")
    def sql(query):
        if "SHOW TASKS" in query:
            raise RuntimeError("not visible")
        if "SHOW STREAMS" in query:
            rows = [{"name": "stream", "stale": False}]
        elif "GROUP BY JOB_TYPE" in query:
            rows = [{"JOB_TYPE": "sttm_publish_projection", "FAILED_COUNT": 1}]
        elif "GROUP BY WORK_ITEM_TYPE" in query:
            rows = [{"WORK_ITEM_TYPE": "semantic_enrichment", "CATEGORY": "missing_pattern", "ITEM_COUNT": 2}]
        else:
            rows = [{"DEAD_LETTER_COUNT": 2}]
        return SimpleNamespace(collect=lambda: rows)
    result = fir_pipeline_health(SimpleNamespace(sql=sql), settings)
    assert result["healthy"] is False
    assert result["visibility"] == "unknown"
    assert result["unavailable_checks"] == ["tasks"]
    assert result["dead_letter_causes"][0]["CATEGORY"] == "missing_pattern"
    assert result["mapping_projections"][0]["FAILED_COUNT"] == 1