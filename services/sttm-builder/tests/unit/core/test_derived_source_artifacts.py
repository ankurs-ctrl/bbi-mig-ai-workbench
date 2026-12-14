"""Open in editor follows the SQL the agent produced; intent uses word boundaries."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.derived_source import derived_sql_hash
from app.core.sttm_builder import STTMBuilderService
from app.schema.common import TableRef
from app.schema.sttm_builder import (
    Interface,
    LearningContext,
    STTMArtifactType,
    STTMBuilderContext,
    STTMBuilderEnvelopeRequest,
    STTMBuilderRequestData,
    STTMOperation,
)

FIXTURE = (
    Path(__file__).resolve().parents[5]
    / "frontend/src/features/sttm/shared/derived-source-intent.fixture.json"
)
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
SQL = "SELECT c.ID, p.PHONE FROM DB.SRC.CONTACTS c JOIN DB.SRC.PHONES p ON p.CONTACT_ID = c.ID"


@pytest.mark.parametrize("case", CASES, ids=[case["text"] for case in CASES])
def test_intent_matches_shared_fixture(case) -> None:
    assert STTMBuilderService._is_derived_source_generation_text(case["text"]) is case["expected"]


def _req(message: str, catalog: list[dict] | None = None) -> STTMBuilderEnvelopeRequest:
    return STTMBuilderEnvelopeRequest(
        request_id="r1",
        operation=STTMOperation.CHAT,
        context=STTMBuilderContext(
            source_tables=[
                TableRef(database="DB", schema="SRC", table="CONTACTS"),
                TableRef(database="DB", schema="SRC", table="PHONES"),
            ],
            learning_context=LearningContext(project_derived_sources=catalog or []),
        ),
        data=STTMBuilderRequestData(intent=Interface.CHAT, message=message),
    )


def test_fenced_sql_becomes_a_draft_without_magic_words() -> None:
    message = f"Here is the query:\n```sql\n{SQL}\n```\nIt keeps one row per phone."
    artifact_type, artifact = STTMBuilderService._coerce_chat_artifact(
        _req("show contacts with their phones"), artifact_type=None, artifact=None, message=message
    )
    assert artifact_type == STTMArtifactType.DERIVED_SOURCE_DRAFT
    assert artifact["sql_text"] == SQL
    assert artifact["open_in_builder"] is True


def test_data_questions_stay_answers() -> None:
    artifact_type, artifact = STTMBuilderService._coerce_chat_artifact(
        _req("how many contacts are there"),
        artifact_type=STTMArtifactType.ANALYST_ANSWER,
        artifact={"sql_text": "SELECT COUNT(*) FROM DB.SRC.CONTACTS"},
    )
    assert artifact_type == STTMArtifactType.ANALYST_ANSWER


def test_multiple_or_non_select_blocks_are_not_promoted() -> None:
    two = f"```sql\n{SQL}\n```\nand\n```sql\n{SQL} WHERE 1=1\n```"
    assert STTMBuilderService._coerce_chat_artifact(
        _req("show contacts with phones"), artifact_type=None, artifact=None, message=two
    ) == (None, None)
    dml = "```sql\nDELETE FROM DB.SRC.CONTACTS\n```"
    assert STTMBuilderService._coerce_chat_artifact(
        _req("show contacts"), artifact_type=None, artifact=None, message=dml
    ) == (None, None)


def test_contract_is_lifted_and_existing_cte_is_offered() -> None:
    catalog = [{"derived_source_id": "d1", "name": "CONTACT_PHONES", "version": 2, "sql_hash": derived_sql_hash(SQL)}]
    artifact_type, artifact = STTMBuilderService._coerce_chat_artifact(
        _req("write the SQL joining contacts and phones", catalog),
        artifact_type=STTMArtifactType.DERIVED_SOURCE_DRAFT,
        artifact={
            "sql_text": SQL,
            "derived_source_contract": {
                "name": "CONTACT_PHONES",
                "purpose": "One row per contact phone",
                "row_grain": "contact x phone",
                "keys": ["ID"],
                "column_semantics": {"PHONE": "Primary phone number"},
            },
        },
    )
    assert artifact_type == STTMArtifactType.DERIVED_SOURCE_DRAFT
    assert artifact["purpose"] == "One row per contact phone"
    assert artifact["grain"] == "contact x phone"
    assert artifact["keys"] == ["ID"]
    assert artifact["column_semantics"][0]["name"] == "PHONE"
    assert artifact["existing_derived_source"] == {"derived_source_id": "d1", "name": "CONTACT_PHONES", "version": 2}
