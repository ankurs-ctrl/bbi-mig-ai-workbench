"""Offline controlled-synthetic harness tests; all external I/O is forbidden/mocked."""
from copy import deepcopy
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import socket
from threading import Event
import time
from types import SimpleNamespace

import httpx
import pytest

from app.core import automap_runtime, snowflake_agent
from app.core.automap_retrieval import AutoMapContext
from app.core.sttm_builder import STTMBuilderService
from app.schema.sttm_builder import STTMBuilderEnvelopeRequest
from tests.unit.core.test_automap_parallel import Archive, Backend, Pool


PATH = Path(__file__).resolve().parents[3] / "scripts" / "test_parallel_automap_dev.py"
spec = importlib.util.spec_from_file_location("parallel_dev_harness", PATH)
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("Unexpected external I/O")
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(STTMBuilderService, "invoke", denied)
    monkeypatch.setattr(STTMBuilderService, "_persist_response_artifact", denied)
    from app.core.mapping_search import MappingSearchService
    monkeypatch.setattr(MappingSearchService, "discover", denied)
    from app.core.local_model_audit import capture
    def no_capture(*args, **kwargs):
        assert not __import__("os").getenv("WORKBENCH_LOCAL_MODEL_AUDIT_DIR")
        return capture(*args, **kwargs)
    monkeypatch.setattr("app.core.local_model_audit.capture", no_capture)


def tool_free(text="Synthetic instructions"):
    return {"instructions": {"orchestration": text}, "tools": None, "tool_resources": None}


class Session:
    def __init__(self, specification=None):
        self.specification = specification or tool_free()
        self.closed = False
        self.queries = []

    def sql(self, statement, **kwargs):
        assert statement in {"DESCRIBE AGENT " + harness.FINAL_AGENT,
                             "DESCRIBE AGENT " + harness.TEST_AGENT}
        self.queries.append(statement)
        row = SimpleNamespace(as_dict=lambda: {"agent_spec": json.dumps(self.specification)})
        return SimpleNamespace(collect=lambda **kwargs: [row])

    def close(self):
        self.closed = True


def answer():
    return {"agent": "AGT_SOURCE_MAPPING", "data": {"result": {"mappings": {
        harness.TARGETS[0]: {"source_attributes": ["contact.CURRENT_EMAIL"], "confidence_score": 0.95,
                             "transformation_classification": "direct", "preprocessing_rule_type": "DIRECT"},
        harness.TARGETS[1]: {"source_attributes": ["person.BIRTH_DATE"], "confidence_score": 0.95,
                             "transformation_classification": "direct", "preprocessing_rule_type": "DIRECT"}}}}}


class HTTP:
    def __init__(self, value=None):
        self.value = answer() if value is None else value
        self.posts = []
        self.gets = []
        self.specification = tool_free("LIVE instructions can differ from the default")
        self.native = None

    def get(self, url, **kwargs):
        assert url.endswith(("/AGT_SOURCE_MAPPING", "/AGT_AUTOMAP_SCAN_DEV_TEST"))
        self.gets.append(url)
        return httpx.Response(200, json={"agent_spec": self.specification})

    def post(self, url, **kwargs):
        assert url.endswith("/AGT_SOURCE_MAPPING:run")
        self.posts.append(kwargs)
        # This is the model/network boundary, not a parser/validator replacement.
        return httpx.Response(200, json={"content": [
            {"type": "text", "text": json.dumps(self.value)}, *(self.native or [])]})


@pytest.fixture
def offline(monkeypatch):
    sessions = []
    native = automap_runtime.RuntimeCaller("SYNTHETIC_USER", "SYNTHETIC_USER", harness.EXPECTED_ROLE, harness.EXPECTED_ACCOUNT)
    monkeypatch.setattr(automap_runtime, "_session_identity", lambda session, **kwargs: native)
    from snowflake.snowpark import Session as SnowparkSession
    def create(_builder):
        session = Session()
        sessions.append(session)
        return session
    monkeypatch.setattr(SnowparkSession.SessionBuilder, "create", create)
    from app.core.snowflake import SnowflakeClient
    monkeypatch.setattr(SnowflakeClient, "get_rest_session_context", lambda _: SimpleNamespace(
        token="DO_NOT_PRINT_SECRET", host=harness.EXPECTED_HOST))
    http = HTTP()
    monkeypatch.setattr(snowflake_agent, "_shared_http_client", lambda _: http)
    monkeypatch.setattr(automap_runtime, "_shared_http_client", lambda _: http)
    pools, archives, backends = [], [], []
    def permit_factory(**kwargs):
        pool = Pool()
        pools.append(pool)
        return pool
    def archive_factory(**kwargs):
        archive = Archive()
        archives.append(archive)
        return archive
    def backend_factory(**kwargs):
        backend = Backend()
        backends.append(backend)
        return backend
    monkeypatch.setattr(automap_runtime, "RuntimeCallAdmission", permit_factory)
    monkeypatch.setattr(automap_runtime, "SnowflakeReductionArchive", archive_factory)
    monkeypatch.setattr(automap_runtime, "SnowflakeScanTransport", backend_factory)
    return SimpleNamespace(sessions=sessions, http=http, pools=pools, archives=archives, backends=backends)


def test_real_invoke_batch_prepare_parse_validate_and_report(offline, monkeypatch, capsys):
    calls = {"parse": 0, "validate": 0}
    original_parse = STTMBuilderService._parse_envelope
    original_validate = STTMBuilderService._validate_auto_map_candidate
    def parse(self, *args):
        calls["parse"] += 1
        return original_parse(self, *args)
    def validate(self, *args):
        calls["validate"] += 1
        return original_validate(self, *args)
    monkeypatch.setattr(STTMBuilderService, "_parse_envelope", parse)
    monkeypatch.setattr(STTMBuilderService, "_validate_auto_map_candidate", validate)
    assert harness.execute("explicit-dev", "synthetic-run", full_mapping=True) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "accepted"
    assert report["history_acceptance"] is False and report["business_persistence"] is False
    assert report["original_payload_unchanged"] is True
    assert report["excluded_tables"] == ["synthetic_oversized"]
    assert len(report["mappings"]) == 2 and all(item["expected_identity"] for item in report["mappings"])
    assert calls["parse"] >= 2 and calls["validate"] >= 4
    assert len(offline.sessions) == 3 and all(item.closed for item in offline.sessions)
    assert len({id(item) for item in offline.sessions}) == 3
    assert offline.archives[0].blobs and 2 <= len(offline.backends[0].requests) <= 8
    assert 1 <= len(offline.http.posts) <= 3
    assert len(offline.http.gets) >= 3
    assert "DO_NOT_PRINT_SECRET" not in json.dumps(report)


@pytest.mark.parametrize("mutation", ["empty", "missing", "wrong", "foreign", "unresolved", "analyst", "search", "tool", "malformed"])
def test_no_false_success_for_invalid_outputs(offline, mutation, capsys):
    value = answer()
    mappings = value["data"]["result"]["mappings"]
    if mutation == "empty":
        mappings.clear()
    elif mutation == "missing":
        mappings.pop(harness.TARGETS[1])
    elif mutation == "wrong":
        mappings[harness.TARGETS[0]]["source_attributes"] = ["contact.FORMER_EMAIL"]
    elif mutation == "foreign":
        mappings[harness.TARGETS[0]]["source_attributes"] = ["foreign.SECRET"]
    elif mutation == "unresolved":
        for mapping in mappings.values():
            mapping.update(source_attributes=[], transformation_classification="unresolved")
    elif mutation in {"analyst", "search", "tool"}:
        value = {"meta": {"delegation": {"tool": {"analyst": "CORTEX_ANALYST",
            "search": "SearchMappingEvidence", "tool": "UnexpectedTool"}[mutation]}}}
    else:
        value = {"private": "DO_NOT_PRINT_BODY"}
    offline.http.value = value
    assert harness.execute("explicit-dev", "synthetic-run", full_mapping=True) == 1
    output = capsys.readouterr().out
    assert '"status": "not_accepted"' in output
    assert "DO_NOT_PRINT" not in output and "foreign.SECRET" not in output
    assert len(offline.http.posts) <= 3


@pytest.mark.parametrize("specification", [{}, {"instructions": {}},
    {**tool_free(), "tools": [{}]}, {**tool_free(), "tools": {}},
    {**tool_free(), "tool_resources": {"Search": {}}},
    {**tool_free(), "orchestration": {"capabilities": {"analytical_search": True}}}])
def test_spec_guards_stop_before_inference(offline, specification):
    offline.http.specification = specification
    with pytest.raises(harness.ProbeSafetyError):
        harness.execute("explicit-dev", "synthetic-run", full_mapping=True)
    assert not offline.http.posts and not offline.backends
    assert all(item.closed for item in offline.sessions)


def test_null_tools_and_different_live_default_instructions_are_not_substituted(offline):
    client = harness.guarded_agent_type()("token", host=harness.EXPECTED_HOST)
    client.metadata_session = Session(tool_free("Actual default instructions"))
    client._retry_attempts = 1
    client.verify_startup()
    client.run_detailed([], agent=harness.FINAL_AGENT)
    assert "instructions" not in offline.http.posts[0]["json"]
    offline.http.specification["instructions"]["orchestration"] = "Changed after startup"
    with pytest.raises(harness.ProbeSafetyError):
        client.run_detailed([], agent=harness.FINAL_AGENT)
    assert len(offline.http.posts) == 1


def test_default_tools_rejected_even_when_get_is_tool_free(offline):
    client = harness.guarded_agent_type()("token", host=harness.EXPECTED_HOST)
    client.metadata_session = Session({**tool_free(), "tools": [{"tool_spec": {"type": "cortex_search"}}]})
    with pytest.raises(harness.ProbeSafetyError):
        client.verify_startup()
    assert not offline.http.posts


def test_native_tools_in_response_rejected(offline, capsys):
    offline.http.native = [{"type": "tool_use", "name": "DO_NOT_PRINT_BODY"}]
    assert harness.execute("explicit-dev", "synthetic-run", full_mapping=True) == 1
    assert "DO_NOT_PRINT_BODY" not in capsys.readouterr().out
    assert len(offline.http.posts) == 1


def test_fixture_is_typed_and_production_settings_unchanged():
    request = STTMBuilderEnvelopeRequest.model_validate(harness.fixture("synthetic", full_mapping=True).original)
    assert len(request.data.attributes) == 2
    assert all(node.kind.value == "PHYSICAL_TABLE" and node.table for node in request.context.relation_graph.nodes)
    assert request.context.relation_graph.edges[0].edge_id
    assert request.data.attributes[1].target_data_type == "DATE"
    full = harness.settings_for_probe(full_mapping=True)
    prep = harness.settings_for_probe()
    assert full.resolved_source_mapping_agent == harness.FINAL_AGENT
    assert full.automap_context_target_seconds == 300 and full.automap_context_max_rounds == 3
    assert full.snowflake_agent_retry_attempts == 1
    assert full.automap_parallel_max_calls == 8 and full.automap_parallel_max_workers == 2
    assert prep.automap_context_max_rounds == 6 and harness.SECONDS == 120


@pytest.mark.parametrize("flag", ["--diagnose-http", "--diagnose-request-validation"])
def test_modes_mutually_exclusive(flag):
    with pytest.raises(SystemExit):
        harness.parser().parse_args(["--connection", "dev", "--full-mapping", flag])


def test_explicit_execute_required(capsys):
    assert harness.main(["--connection", "dev", "--full-mapping"]) == 2
    assert "not_executed" in capsys.readouterr().out


@pytest.mark.parametrize("change", ["account", "role", "user"])
def test_identity_guards(monkeypatch, change):
    expected = automap_runtime.RuntimeCaller("user", "user", harness.EXPECTED_ROLE, harness.EXPECTED_ACCOUNT)
    actual = replace(expected, **{{"account": "account_namespace", "role": "role", "user": "native_user"}[change]: "OTHER.ACCOUNT" if change == "account" else "foreign"})
    monkeypatch.setattr(automap_runtime, "_session_identity", lambda _: actual)
    with pytest.raises(harness.ProbeSafetyError):
        harness.validate_identity(object(), expected)


@pytest.mark.parametrize("change", ["warnings", "excluded", "payload", "coverage", "zero_calls"])
def test_acceptance_requires_all_evidence_guards(offline, monkeypatch, capsys, change):
    from app.core import automap_batch
    real = automap_batch.invoke_batch
    def invoke(service, request, decision):
        raw, thread, metadata = real(service, request, decision)
        details = metadata["auto_map_retrieval"]
        parallel = details["parallel_preparation"]
        if change == "warnings":
            parallel["warnings"] = []
        elif change == "excluded":
            for warning in parallel["warnings"]:
                if warning["code"] == "table_context_oversized":
                    warning["field"] = "table:wrong"
        elif change == "payload":
            service.synthetic_store.original["request_id"] = "mutated"
        elif change == "coverage":
            parallel["coverage"]["mapping_blocked"] = True
        else:
            details["model_call_count"] = 0
        return raw, thread, metadata
    monkeypatch.setattr(automap_batch, "invoke_batch", invoke)
    assert harness.execute("explicit-dev", "synthetic-run", full_mapping=True) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "not_accepted"


def test_real_validator_rejects_missing_join_without_weakening_fixture(offline, monkeypatch, capsys):
    original = harness.fixture
    def disconnected(*args, **kwargs):
        value = deepcopy(original(*args, **kwargs).original)
        value["context"]["relation_graph"]["edges"] = []
        return AutoMapContext(value)
    monkeypatch.setattr(harness, "fixture", disconnected)
    assert harness.execute("explicit-dev", "synthetic-run", full_mapping=True) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "not_accepted"


def test_default_spec_drift_rejected_before_next_call(offline):
    client = harness.guarded_agent_type()("token", host=harness.EXPECTED_HOST)
    client.metadata_session = Session()
    client._retry_attempts = 1
    client.verify_startup()
    client.metadata_session.specification = tool_free("changed default")
    with pytest.raises(harness.ProbeSafetyError):
        client.run_detailed([], agent=harness.FINAL_AGENT)
    assert not offline.http.posts


@pytest.mark.parametrize("change", ["agent", "retry", "limit", "thread", "config"])
def test_final_call_guard(offline, change):
    client = harness.guarded_agent_type()("token", host=harness.EXPECTED_HOST)
    client.metadata_session = Session()
    client._retry_attempts = 1
    client.verify_startup()
    kwargs = {"agent": harness.FINAL_AGENT}
    if change == "agent":
        kwargs["agent"] = "FOREIGN.AGENT.NAME"
    elif change == "retry":
        client._retry_attempts = 2
    elif change == "limit":
        client.final_calls = 3
    elif change == "thread":
        kwargs["thread_id"] = "foreign"
    else:
        kwargs["run_config"] = {}
    with pytest.raises(harness.ProbeSafetyError):
        client.run_detailed([], **kwargs)
    assert not offline.http.posts


def test_cleanup_attempts_all_owned_sessions_on_close_error(offline, monkeypatch):
    original = Session.close
    def close(session):
        original(session)
        if session is offline.sessions[-1]:
            raise RuntimeError("DO_NOT_PRINT_SECRET")
    monkeypatch.setattr(Session, "close", close)
    with pytest.raises(harness.ProbeSafetyError):
        harness.execute("explicit-dev", "synthetic-run", full_mapping=True)
    assert len(offline.sessions) == 3 and all(session.closed for session in offline.sessions)


def test_three_sessions_must_have_same_identity(offline, monkeypatch):
    calls = []
    def identity(session):
        calls.append(session)
        return automap_runtime.RuntimeCaller("user", "foreign" if len(calls) == 3 else "user",
                                             harness.EXPECTED_ROLE, harness.EXPECTED_ACCOUNT)
    monkeypatch.setattr(automap_runtime, "_session_identity", identity)
    with pytest.raises(harness.ProbeSafetyError):
        harness.execute("explicit-dev", "synthetic-run", full_mapping=True)
    assert len(calls) == 3 and all(session.closed for session in offline.sessions)
    assert not offline.http.gets and not offline.http.posts


def test_default_preparation_still_120_seconds_without_final_calls(offline, capsys):
    assert harness.execute("explicit-dev", "synthetic-run") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == "parallel_preparation_only"
    assert report["final_mapping_validation"] == "not_run"
    assert not offline.http.posts and not offline.http.gets
    assert all(request.deadline <= time.monotonic() + 120 for request in offline.backends[0].requests)


def test_full_mode_disables_local_audit_environment(offline, monkeypatch, capsys):
    monkeypatch.setenv("WORKBENCH_LOCAL_MODEL_AUDIT_DIR", "DO_NOT_WRITE")
    monkeypatch.setenv("APP_ENV", "local")
    assert harness.execute("explicit-dev", "synthetic-run", full_mapping=True) == 0
    assert "DO_NOT_WRITE" not in capsys.readouterr().out


def test_cli_routes_full_and_default_without_live_calls(monkeypatch):
    import logging
    import warnings
    previous_logging = logging.root.manager.disable
    previous_warnings = warnings.filters[:]
    calls = []
    monkeypatch.setattr(harness, "configure_tls", lambda _: None)
    monkeypatch.setattr(harness, "execute", lambda *args, **kwargs: calls.append(kwargs) or 0)
    try:
        assert harness.main(["--connection", "dev", "--execute", "--full-mapping"]) == 0
        assert harness.main(["--connection", "dev", "--execute"]) == 0
        assert calls == [{"full_mapping": True}, {}]
    finally:
        logging.disable(previous_logging)
        warnings.filters[:] = previous_warnings


def test_get_failure_stops_before_any_model_or_archive(offline, monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.ConnectError("DO_NOT_PRINT_SECRET")
    monkeypatch.setattr(offline.http, "get", fail)
    with pytest.raises(httpx.ConnectError):
        harness.execute("explicit-dev", "synthetic-run", full_mapping=True)
    assert not offline.http.posts and not offline.archives
    assert all(session.closed for session in offline.sessions)


def test_wrong_rest_host_stops_before_specification_get(offline, monkeypatch):
    from app.core.snowflake import SnowflakeClient
    monkeypatch.setattr(SnowflakeClient, "get_rest_session_context", lambda _: SimpleNamespace(
        token="secret", host="foreign.snowflakecomputing.com"))
    with pytest.raises(harness.ProbeSafetyError):
        harness.execute("explicit-dev", "synthetic-run", full_mapping=True)
    assert not offline.http.gets and all(session.closed for session in offline.sessions)


def test_elapsed_metadata_budget_prevents_final_post(offline, monkeypatch):
    client = harness.guarded_agent_type()("token", host=harness.EXPECTED_HOST)
    client.metadata_session = Session()
    client._retry_attempts = 1
    client.verify_startup()
    clock = iter([0, 0, 2])
    monkeypatch.setattr(harness.time, "monotonic", lambda: next(clock))
    with pytest.raises(harness.ProbeSafetyError):
        client.run_detailed([], agent=harness.FINAL_AGENT, request_timeout=1)
    assert not offline.http.posts


def test_pool_owned_exclusive_failure_deadline_and_cancel():
    sessions = [object(), object()]
    cancellation = Event()
    pool = harness.SessionPool(sessions, time.monotonic() + 10, cancellation)
    with pool.lease() as first:
        with pool.lease() as second:
            assert first is not second
    with pytest.raises(ValueError):
        with pool.lease():
            raise ValueError("failure")
    with pytest.raises(harness.ProbeSafetyError):
        with pool.lease():
            pass
    for expired, canceled in [(True, False), (False, True)]:
        cancellation = Event()
        if canceled:
            cancellation.set()
        pool = harness.SessionPool(sessions, time.monotonic() + (-1 if expired else 10), cancellation)
        with pytest.raises((TimeoutError, harness.ProbeSafetyError)):
            with pool.lease():
                pass
    with pytest.raises(harness.ProbeSafetyError):
        harness.SessionPool([sessions[0], sessions[0]], time.monotonic() + 10, Event())
