"""Chat stream: the answer streams, response.completed precedes the durable writes."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

from app.core import sttm_builder as module
from app.core.sttm_builder import STTMBuilderService
from app.schema.sttm_builder import (
    STTMBuilderEnvelopeRequest,
    STTMBuilderResponse,
    STTMStatus,
)

ANSWER = "Contacts join households on **HOUSEHOLD_ID**."
ENVELOPE = json.dumps({"contract_version": "1.0", "data": {"intent": "CHAT", "status": "completed", "message": ANSWER}})


def _request() -> STTMBuilderEnvelopeRequest:
    return STTMBuilderEnvelopeRequest.model_validate(
        {
            "contract_version": "1.0",
            "request_id": "req-stream",
            "operation": "sttm.chat",
            "context": {"logical_conversation_id": "conv-1"},
            "data": {"intent": "CHAT", "message": "how do contacts relate to households?"},
        }
    )


def _service(log: list[str], *, deferred: bool = True) -> STTMBuilderService:
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace(
        assistant_streaming_v2=True, chat_deferred_writes_v1=deferred, agent_oversize_retry_v1=False,
        agent_request_scoped_analyst_v1=False,
    )
    continuity = SimpleNamespace(
        logical_conversation_id="conv-1", checkpoint_artifact_id=None, rolled_over=False,
        segment_number=1, physical_thread_id=None, rollover_reason=None,
    )
    stubs = {
        "_with_intent_route": lambda req: req,
        "_sanitize_request_semantic_context": lambda req: req,
        "_build_governance_decision": lambda req: None,
        "_should_reuse_prefetched_semantic_context": lambda req: True,
        "_should_bypass_semantic_refresh": lambda req: True,
        "_with_semantic_context": lambda req: (req, None),
        "_govern_request_for_model": lambda req, decision: req,
        "_should_use_analyst": lambda req, refresh: False,
        "_build_agent_payload": lambda req, emergency=False: "packed",
        "_prepare_conversation_continuity": lambda req, text, force_rollover_reason=None: continuity,
        "_messages_with_continuity": lambda text, cont: [],
        "_should_reset_thread": lambda req: False,
        "_resolved_agent_name": lambda req: "AGT_STTM_BUILDER",
        "_analyst_delegation": lambda response: None,
        "_needs_analyst_derived_fallback": lambda req, response: False,
    }
    for name, value in stubs.items():
        setattr(service, name, value)
    service._model_guard = SimpleNamespace(assert_model_target_allowed=lambda **_: None)
    service._postflight_guard = SimpleNamespace(finalize_sttm_response=lambda response, decision: response)

    def stream_events(messages, **_):
        for index in range(0, len(ENVELOPE), 7):
            yield "response.text.delta", {"text": ENVELOPE[index : index + 7]}
        yield "response", {"content": [{"type": "text", "text": ENVELOPE}]}

    service._agent = SimpleNamespace(stream_events=stream_events)

    def build_chat_response(req, **kwargs):
        return STTMBuilderResponse.from_invocation(
            req, thread_id="t1", parent_message_id=None, agent=None, result=None,
            message=ANSWER, status=STTMStatus.COMPLETED,
        )

    service._build_chat_response = build_chat_response

    def persist(req, response, *, continuity=None, artifact_id=None):
        log.append(f"write:artifact:{artifact_id}")
        return artifact_id or "artifact_sync"

    service._persist_response_artifact = persist
    service._complete_conversation_continuity = lambda *a, **k: log.append("write:continuity")
    service._persist_continuity_turns = lambda *a, **k: log.append("write:turns")
    return service


def _events(service: STTMBuilderService, log: list[str]) -> list[tuple[str, dict]]:
    parsed = []
    for raw in service.invoke_stream(_request()):
        name, data = raw.split("\n", 1)
        event = name.removeprefix("event: ")
        payload = json.loads(data.removeprefix("data: ").strip())
        log.append(f"event:{event}")
        parsed.append((event, payload))
    return parsed


def test_answer_streams_and_writes_follow_completion() -> None:
    log: list[str] = []
    events = _events(_service(log), log)

    streamed = "".join(data["text"] for name, data in events if name == "response.text.delta")
    assert streamed == ANSWER  # only data.message, never raw JSON

    completed_at = log.index("event:response.completed")
    write_positions = [i for i, item in enumerate(log) if item.startswith("write:")]
    assert write_positions and min(write_positions) > completed_at

    final = dict(events)["response.completed"]
    artifact_ref = final["meta"]["artifact_refs"][0]["artifact_id"]
    assert f"write:artifact:{artifact_ref}" in log  # the id handed out is the id written
    created = [data["artifact_id"] for name, data in events if name == "artifact.created"]
    assert created == [artifact_ref]

    timings = final["meta"]["timings_ms"]
    for key in ("first_event_ms", "semantic_ms", "payload_ms", "continuity_ms", "agent_ms", "first_text_ms", "total_ms"):
        assert key in timings


def test_writes_stay_inline_when_deferral_is_off() -> None:
    log: list[str] = []
    _events(_service(log, deferred=False), log)
    assert log.index("write:artifact:None") < log.index("event:response.completed")


def test_next_turn_waits_for_pending_writes() -> None:
    done = module._begin_turn_writes("conv-wait")
    released: list[float] = []

    def finish():
        time.sleep(0.2)
        module._end_turn_writes("conv-wait", done)

    threading.Thread(target=finish).start()
    started = time.perf_counter()
    module._wait_for_turn_writes("conv-wait")
    released.append(time.perf_counter() - started)
    assert released[0] >= 0.15
    module._wait_for_turn_writes("conv-other")  # nothing pending: returns at once
