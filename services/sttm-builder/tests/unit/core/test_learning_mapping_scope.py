"""The source CRM and logical target reach pattern ranking even when the client omits them."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.core import learning_retrieval
from app.core.config import Settings
from app.core.learning_retrieval import LearningRetrievalService, invalidate_learning_context_cache
from app.schema.sttm_builder import STTMBuilderContext


class _Row(dict):
    def as_dict(self):
        return dict(self)


@pytest.fixture(autouse=True)
def _clear_caches():
    invalidate_learning_context_cache()
    yield
    invalidate_learning_context_cache()


def _service(rows):
    session = MagicMock()
    session.session_id = "s1"
    session.sql.return_value.collect.return_value = rows
    return LearningRetrievalService(session, Settings()), session


def test_stored_scope_is_resolved_once_and_cached() -> None:
    service, session = _service([_Row(SOURCE_SYSTEM_KEY="redtail", LOGICAL_TARGET_KEY="CRM.ACCOUNTS")])

    assert service._resolve_mapping_scope("p1", "s1") == ("REDTAIL", "CRM.ACCOUNTS")
    assert service._resolve_mapping_scope("p1", "s1") == ("REDTAIL", "CRM.ACCOUNTS")
    assert session.sql.call_count == 1
    sql = session.sql.call_args.args[0]
    assert "STTM_METADATA:source_system_key" in sql
    assert "PROJECT_METADATA:source_system_key" in sql
    assert session.sql.call_args.kwargs["params"] == ["p1", "s1"]


def test_scope_lookup_failure_degrades_to_none() -> None:
    service, session = _service([])
    session.sql.side_effect = RuntimeError("no access")
    assert service._resolve_mapping_scope("p1", None) == (None, None)
    assert service._resolve_mapping_scope(None, None) == (None, None)


def test_supplied_intent_skips_the_lookup(monkeypatch) -> None:
    service, _ = _service([])
    lookups: list[tuple] = []
    monkeypatch.setattr(service, "_resolve_mapping_scope", lambda *args: lookups.append(args) or (None, None))
    monkeypatch.setattr(service, "_resolve_fir_epoch", lambda *args: "e")
    captured: dict = {}

    def stop(*args, **kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop")

    # Fail fast right after scope resolution; the cache payload records the inputs.
    monkeypatch.setattr(learning_retrieval.hashlib, "sha256", stop)
    with pytest.raises(RuntimeError):
        service.get_comprehensive_learning_context(
            project_id="p1",
            source_tables=[],
            target_table="DB.T.ACCOUNTS",
            target_columns=[],
            mapping_intent={"source_system_key": "REDTAIL", "logical_target_key": "CRM.ACCOUNTS"},
        )
    assert lookups == []


def test_explicit_null_intent_falls_back_to_workspace_intent() -> None:
    context = STTMBuilderContext.model_validate(
        {
            "mapping_intent": None,
            "workspace_context": {"mapping_intent": {"source_system_key": "REDTAIL"}},
        }
    )
    assert context.mapping_intent == {"source_system_key": "REDTAIL"}


def test_project_business_context_reaches_the_agent_context() -> None:
    service, session = _service([
        _Row(
            PROJECT_ID="801", PROJECT_NAME="Test v4", PROJECT_DESCRIPTION="Testing new feature",
            PROJECT_DOMAIN="Finance", INTENDED_OUTCOME="Publish-ready accounts", BUSINESS_PROCESS="Servicing",
            SOURCE_SYSTEM_KEY="SALESFORCE", STTM_COUNT=10, PUBLISHED_COUNT=2,
        )
    ])

    context = service._get_project_context(project_id="801", source_tables=["DB.S.ACCOUNT"])

    assert context.domain == "Finance"  # previously copied from the description
    assert context.intended_outcome == "Publish-ready accounts"
    assert context.business_process == "Servicing"
    assert context.source_system_key == "SALESFORCE"
    assert context.published_count == 2
    sql = session.sql.call_args.args[0]
    assert "PROJECT_METADATA:intended_outcome" in sql
    assert "TBL_STTM_VERSIONS" in sql

def test_project_cte_catalog_is_compact_and_skips_placeholder_text() -> None:
    service, session = _service([
        _Row(
            DERIVED_SOURCE_ID="d1", DERIVED_SOURCE_NAME="PhoneMobile", VERSION=2, OWNER_PROJECT="p1",
            BUSINESS_DESCRIPTION="Derived relation PhoneMobile generated from the selected source graph.",
            PURPOSE="One mobile phone per contact", PROJECTED_DESCRIPTION=None,
            OUTPUT_COLUMNS='[{"name": "CONTACT_ID"}, {"name": "PHONE"}]',
            SOURCE_TABLES='[{"database": "DB", "schema": "SRC", "table": "PHONES"}]',
            PHYSICAL_VIEW_NAME="DSV_FIR_D1", SQL_HASH="abc",
        )
    ])

    catalog = service._get_project_derived_sources("p1", ["db.src.phones"])

    assert catalog == [{
        "derived_source_id": "d1", "name": "PhoneMobile", "version": 2,
        "description": "One mobile phone per contact",
        "source_tables": ["DB.SRC.PHONES"], "output_columns": ["CONTACT_ID", "PHONE"],
        "physical_view_name": "DSV_FIR_D1", "sql_hash": "abc", "scope": "project",
    }]
    sql = session.sql.call_args.args[0]
    assert "PARTITION BY SQL_HASH" in sql  # identical CTEs saved repeatedly appear once
    assert "'DB.SRC.PHONES'" in sql