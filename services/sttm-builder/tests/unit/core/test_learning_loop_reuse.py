"""Publish -> reuse learning loop: reuse identity, support, retrieval and pre-fill."""

import json
import threading

from fastapi import Request

from app.core.auto_mapping_proxy import AutoMappingProxyClient
from app.core.config import Settings
from app.core.target_mapping_patterns import (
    TargetMappingPatternService,
    reuse_key_for,
)
from app.schema.common import TableRef
from app.schema.fir_patterns import TargetMappingPatternV2
from app.schema.sttm_builder import (
    AttributeMapping,
    Interface,
    LearningContext,
    SourceMappingResult,
    STTMBuilderContext,
    STTMBuilderEnvelopeRequest,
    STTMBuilderRequestData,
    STTMBuilderResponse,
    STTMOperation,
    STTMStatus,
    SubAgent,
    TargetAttributeItem,
)

TARGET = TableRef(database="DB", schema="TGT", table="ACCOUNTS")
SOURCE = TableRef(database="DB", schema="SRC", table="CLIENT")


def _reuse_key(**overrides) -> str:
    values = {
        "target_key": "DB.TGT.ACCOUNTS",
        "target_column": "NAME",
        "source_system": "EVERNEST",
        "mode": "direct",
        "source_columns": ["DB.SRC.CLIENT.FULL_NAME"],
        "expression": None,
        "placeholder": None,
        "project_scope": None,
    }
    values.update(overrides)
    return reuse_key_for(**values)


def test_reuse_key_ignores_environment_qualifiers_and_formatting() -> None:
    assert _reuse_key() == _reuse_key(source_columns=["UAT_DB.OTHER_SCHEMA.CLIENT.FULL_NAME"])
    assert _reuse_key(expression="TRIM(c.FULL_NAME)") == _reuse_key(expression='trim( "CLIENT"."FULL_NAME" )')
    assert _reuse_key() != _reuse_key(source_columns=["DB.SRC.CONTACT.FULL_NAME"])
    assert _reuse_key() != _reuse_key(target_column="DESCRIPTION")


def test_document_extraction_gives_republished_rows_the_same_reuse_key() -> None:
    service = TargetMappingPatternService(None, Settings())  # type: ignore[arg-type]
    document = {
        "target_table": "DB.TGT.ACCOUNTS",
        "source_system": "EVERNEST",
        "source_tables": ["DB.SRC.CLIENT"],
        "column_mappings": [
            {"target_column": "NAME", "source_columns": ["DB.SRC.CLIENT.FULL_NAME"], "field_definition": "v1"}
        ],
    }
    first = service.extract_document_patterns(
        asset_id="a", project_id="p", parsed_document=document,
        evidence_class="published_mapping", base_confidence=0.97,
    )[0]
    reworded = {
        **document,
        "column_mappings": [{**document["column_mappings"][0], "field_definition": "reworded", "processing_order": 9}],
    }
    second = service.extract_document_patterns(
        asset_id="b", project_id="p", parsed_document=reworded,
        evidence_class="published_mapping", base_confidence=0.97,
    )[0]

    assert first.reuse_key and first.reuse_key == second.reuse_key
    assert first.content_hash != second.content_hash


class _MergeSession:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def sql(self, statement: str):
        self.statements.append(statement)
        return type("Q", (), {"collect": lambda _self: []})()


def _pattern(sttm_id: str, confidence: float = 0.97) -> TargetMappingPatternV2:
    return TargetMappingPatternV2(
        pattern_id=f"tmp_{sttm_id}_{confidence}",
        sttm_id=sttm_id,
        target_contract={"target_fqn": "DB.TGT.ACCOUNTS", "target_column": "NAME"},
        source_compatibility_signature="sig",
        mapping_recipe={"mode": "direct", "source_dependencies": ["DB.SRC.CLIENT.FULL_NAME"]},
        validation_status="published",
        confidence=confidence,
        provenance={"evidence_class": "published_mapping"},
        content_hash=f"hash_{sttm_id}_{confidence}",
        reuse_key="reuse_same",
    )


def _merge_rows(statement: str) -> list[dict]:
    literal = statement.split("PARSE_JSON(", 1)[1].split(")))", 1)[0].strip()
    return json.loads(literal[1:-1].replace("''", "'").replace("\\\\", "\\"))


def test_upsert_sends_one_row_per_reuse_key_and_counts_only_new_evidence() -> None:
    session = _MergeSession()
    service = TargetMappingPatternService(session, Settings())  # type: ignore[arg-type]

    count = service.upsert_patterns([_pattern("8101", 0.9), _pattern("8101", 0.97)])

    merge = next(item for item in session.statements if item.lstrip().startswith("MERGE"))
    rows = _merge_rows(merge)
    assert count == 1
    assert [row["confidence"] for row in rows] == [0.97]
    assert rows[0]["support_key"] == "sttm:8101"
    # Re-saving the same mapping must not raise support; another mapping does.
    assert "NOT ARRAY_CONTAINS(source.SUPPORT_KEY::VARIANT" in merge
    assert "'support_keys'" in merge
    assert "target.PATTERN_PAYLOAD:reuse_key::STRING = source.REUSE_KEY" in merge
    # The shared CLAIM_KEY column belongs to the deep-agent control plane.
    assert "CLAIM_KEY" not in merge


class _RetrievalSession:
    def __init__(self, pattern: TargetMappingPatternV2) -> None:
        self.pattern = pattern

    def sql(self, statement: str):
        payload = json.dumps(self.pattern.model_dump(mode="json"), default=str)
        row = type("R", (), {"as_dict": lambda _self: {
            "PATTERN_PAYLOAD": payload, "SUPPORT_COUNT": 2, "CONTRADICTION_COUNT": 0,
            "VALIDATION_STATUS": "published", "CONFIDENCE": 0.98,
        }})()
        rows = [row, row] if "SELECT PATTERN_PAYLOAD" in statement else []
        return type("Q", (), {"collect": lambda _self: rows})()


def test_exactness_follows_the_columns_a_pattern_reads() -> None:
    pattern = _pattern("8101").model_copy(
        update={"source_system_profile": {"source_tables": ["DB.SRC.CLIENT", "DB.SRC.EMAIL"]}}
    )
    service = TargetMappingPatternService(_RetrievalSession(pattern), Settings())  # type: ignore[arg-type]

    candidates = service.retrieve_candidates(
        target_table="DB.TGT.ACCOUNTS",
        target_columns=["NAME"],
        source_tables=["UAT.SRC.CLIENT"],
        source_columns=["UAT.SRC.CLIENT.FULL_NAME"],
    )

    # Keep the evidence, but do not certify unknown type/grain as compatible.
    assert len(candidates) == 1
    assert candidates[0].compatibility_tier == 1
    assert candidates[0].decision == "unresolved"
    assert candidates[0].compatibility_checks["types_compatible"] is None
    assert candidates[0].compatibility_checks["grain_compatible"] is None


def _candidate(
    *,
    target_column: str = "NAME",
    source: str = "DB.SRC.CLIENT.FULL_NAME",
    evidence: str = "published_mapping",
    confidence: float = 0.98,
    support: int = 2,
    expression: str | None = None,
    pattern_id: str = "pattern_1",
) -> dict:
    return {
        "pattern": {
            "pattern_id": pattern_id,
            "target_contract": {"target_fqn": "DB.TGT.ACCOUNTS", "target_column": target_column},
            "mapping_recipe": {"mode": "direct", "source_dependencies": [source], "expression": expression},
            "validation_status": "published" if evidence == "published_mapping" else "accepted",
            "provenance": {"evidence_class": evidence},
            "confidence": confidence,
            "support_count": support,
            "contradiction_count": 0,
        },
        "compatibility_tier": 1,
        "decision": "accept_exact_precedent",
    }


def _request(candidates: list[dict], columns: list[str], *, source_table: str = "DB.SRC.CLIENT") -> STTMBuilderEnvelopeRequest:
    return STTMBuilderEnvelopeRequest(
        request_id="request-claims",
        operation=STTMOperation.AUTO_MAP,
        context=STTMBuilderContext(
            source_tables=[SOURCE],
            target_table=TARGET,
            selected_columns_by_table={source_table: ["FULL_NAME", "EMAIL"]},
            learning_context=LearningContext(target_mapping_patterns=candidates),
        ),
        data=STTMBuilderRequestData(
            intent=Interface.AUTO_MAP,
            attributes=[TargetAttributeItem(target_table=TARGET, target_attribute=name) for name in columns],
        ),
    )


def _http_request() -> Request:
    return Request({"type": "http", "method": "POST", "path": "/", "headers": []})


def _model_response(req: STTMBuilderEnvelopeRequest) -> STTMBuilderResponse:
    return STTMBuilderResponse.from_invocation(
        req,
        thread_id="worker",
        parent_message_id=None,
        agent=SubAgent.SOURCE_MAPPING_AGENT,
        result=SourceMappingResult(
            mappings={
                item.target_attribute: AttributeMapping(
                    source_attributes=["DB.SRC.CLIENT.EMAIL"], confidence_score=0.7
                )
                for item in req.data.attributes or []
            }
        ),
        message="ok",
        status=STTMStatus.COMPLETED,
    )


def _proxy(monkeypatch, calls: list[STTMBuilderEnvelopeRequest]) -> AutoMappingProxyClient:
    proxy = AutoMappingProxyClient(
        Settings(_env_file=None, AUTH_MODE="custom_oauth", AUTO_MAPPING_SERVICE_URL="http://worker.internal:8000")
    )
    lock = threading.Lock()

    def fake_invoke_batch(req, *, headers, batch_index):  # type: ignore[no-untyped-def]
        with lock:
            calls.append(req)
        from app.core.automap_row_candidates import validate_row_candidates
        from types import SimpleNamespace
        return validate_row_candidates(SimpleNamespace(), req, _model_response(req))

    monkeypatch.setattr(proxy, "_invoke_batch", fake_invoke_batch)
    return proxy


def test_agent_maps_every_column_with_learned_patterns_as_evidence(monkeypatch) -> None:
    calls: list[STTMBuilderEnvelopeRequest] = []
    proxy = _proxy(monkeypatch, calls)
    correction = _candidate(source="DB.SRC.CLIENT.EMAIL", evidence="explicit_user_correction", pattern_id="fix")

    response = proxy.invoke(
        _http_request(), _request([_candidate(), correction], ["EMAIL_ADDRESS", "NAME", "PHONE"])
    )

    # Learned evidence never bypasses the agent; it decides between competing patterns.
    mapped = sorted(item.target_attribute for req in calls for item in req.data.attributes or [])
    assert mapped == ["EMAIL_ADDRESS", "NAME", "PHONE"]
    for req in calls:
        patterns = req.context.learning_context.target_mapping_patterns
        assert {item["pattern"]["pattern_id"] for item in patterns} == {"pattern_1", "fix"}
    assert sorted(response.result.mappings) == ["EMAIL_ADDRESS", "NAME", "PHONE"]
    assert "learned_prefill" not in response.meta


def test_backfill_counts_each_mapping_once_and_supersedes_duplicates() -> None:
    from scripts.backfill_fir_reuse_keys import plan

    payload = _pattern("x").model_dump(mode="json")
    rows = [
        # One mapping re-saved eight times, and the same mapping published elsewhere.
        {"PATTERN_ID": "a", "STTM_ID": "8101", "CONFIDENCE": 0.97, "SUPPORT_COUNT": 8,
         "VALIDATION_STATUS": "published", "PATTERN_PAYLOAD": payload, "UPDATED_AT": "2026-10-08"},
        {"PATTERN_ID": "b", "STTM_ID": "9001", "CONFIDENCE": 0.95, "SUPPORT_COUNT": 1,
         "VALIDATION_STATUS": "published", "PATTERN_PAYLOAD": json.dumps(payload), "UPDATED_AT": "2026-10-09"},
    ]

    updates, superseded = plan(rows)

    kept = next(item for item in updates if item["superseded_by"] is None)
    assert superseded == 1
    assert kept["pattern_id"] == "a"
    assert kept["support_keys"] == ["sttm:8101", "sttm:9001"]
    assert kept["support_count"] == 2
    assert kept["confidence"] == 0.98
    assert next(item for item in updates if item["pattern_id"] == "b")["superseded_by"] == "a"
