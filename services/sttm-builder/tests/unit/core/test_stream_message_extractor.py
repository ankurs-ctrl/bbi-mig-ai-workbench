"""The visible answer streams out of the agent's JSON envelope as it is generated."""
from __future__ import annotations

import json

import pytest

from app.core.sttm_builder import _EnvelopeMessageExtractor, _StructuredAnswerDeltaFilter

MESSAGE = 'Here is **the plan**:\n- Join "A" to B\\C\n- Café ✓ 😀 done'
ENVELOPE = json.dumps(
    {
        "contract_version": "1.0",
        "request_id": "r1",
        "context": {"data": {"message": "not this"}, "notes": [{"message": "nor this"}]},
        "error": None,
        "data": {
            "intent": "CHAT",
            "result": {"message": "nor this either", "items": ["{", "}"]},
            "message": MESSAGE,
            "artifact": {"message": "after"},
        },
        "warnings": [{"message": "late"}],
    },
    ensure_ascii=True,
)


def _stream(text: str, size: int) -> str:
    filt = _StructuredAnswerDeltaFilter()
    return "".join(filt.push(text[i : i + size]) or "" for i in range(0, len(text), size))


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 64, 10_000])
def test_only_data_message_is_streamed_for_any_chunk_size(size: int) -> None:
    assert _stream(ENVELOPE, size) == MESSAGE


def test_fenced_envelope_and_plain_text() -> None:
    assert _stream("```json\n" + ENVELOPE + "\n```", 4) == MESSAGE
    assert _stream("A plain markdown answer.", 3) == "A plain markdown answer."


def test_text_arrives_progressively() -> None:
    extractor = _EnvelopeMessageExtractor()
    head, tail = ENVELOPE.split('"message": "Here', 1)
    assert extractor.push(head) == ""
    first = extractor.push('"message": "Here is')
    assert first == "Here is"
    assert extractor.push(" **the") == " **the"


def test_envelope_without_message_streams_nothing() -> None:
    assert _stream(json.dumps({"data": {"intent": "CHAT", "result": {"x": 1}}}), 5) == ""
