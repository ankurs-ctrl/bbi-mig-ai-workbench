from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent_runtime import model_adapter


def _capture_model(
    monkeypatch: pytest.MonkeyPatch,
    *,
    model: str = "claude-sonnet-4-5",
    **overrides: Any,
) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake_chat_open_ai(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return captured

    monkeypatch.setattr(model_adapter, "SnowflakeCortexChatOpenAI", fake_chat_open_ai)
    model_adapter.build_snowflake_cortex_model(
        host="acme.snowflakecomputing.com",
        oauth_token="test-token",
        model=model,
        **overrides,
    )
    captured["http_client"].close()
    asyncio.run(captured["http_async_client"].aclose())
    return captured


def test_local_session_token_uses_snowflake_authorization_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_model(monkeypatch, auth_mode="snowflake_token")

    assert captured["default_headers"] == {
        "Authorization": 'Snowflake Token="test-token"',
    }


def test_delegated_oauth_uses_oauth_token_type_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_model(monkeypatch, auth_mode="oauth_bearer")

    assert captured["default_headers"] == {
        "X-Snowflake-Authorization-Token-Type": "OAUTH",
    }
    assert "model_kwargs" not in captured
    assert "disable_streaming" not in captured


def test_unknown_auth_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unsupported Snowflake Cortex auth mode"):
        model_adapter.build_snowflake_cortex_model(
            host="acme.snowflakecomputing.com",
            oauth_token="test-token",
            model="claude-sonnet-4-5",
            auth_mode="unexpected",
        )


def test_reasoning_effort_is_only_sent_to_openai_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anthropic = _capture_model(monkeypatch, reasoning_effort="low")
    assert "reasoning_effort" not in anthropic

    openai = _capture_model(
        monkeypatch,
        model="openai-gpt-5.2",
        reasoning_effort="high",
    )
    assert openai["reasoning_effort"] == "high"


def test_completed_tool_history_is_normalized_without_losing_results() -> None:
    messages = [
        SystemMessage(content="Use governed tools."),
        HumanMessage(content="Find the best loan source."),
        AIMessage(
            content="I will inspect the catalog.",
            tool_calls=[
                {
                    "id": "call-1",
                    "name": "search_catalog",
                    "args": {"query": "loan income"},
                    "type": "tool_call",
                }
            ],
        ),
        ToolMessage(
            content='{"matches":["DB.SCHEMA.LOAN"]}',
            tool_call_id="call-1",
        ),
    ]

    normalized = model_adapter.normalize_cortex_tool_history(messages)

    assert not any(isinstance(message, ToolMessage) for message in normalized)
    assert not any(
        isinstance(message, AIMessage) and message.tool_calls for message in normalized
    )
    assert any(
        isinstance(message, HumanMessage)
        and "Verified result from search_catalog" in str(message.content)
        and "DB.SCHEMA.LOAN" in str(message.content)
        for message in normalized
    )


def test_full_plan_output_limit_is_explicit_and_configurable(monkeypatch):
    assert _capture_model(monkeypatch)["max_completion_tokens"] == 16_384
    assert _capture_model(monkeypatch, max_completion_tokens=8192)["max_completion_tokens"] == 8192


@pytest.mark.parametrize("reason", ["length", "max_tokens", "max_completion_tokens"])
def test_truncated_decision_is_not_executed_or_silently_retried(reason):
    from types import SimpleNamespace
    from app.agent_runtime.execution import ExecutionBudget, SharedBudgetMiddleware, ModelOutputTruncatedError
    events = []
    middleware = SharedBudgetMiddleware(ExecutionBudget(model_limit=5, tool_limit=10),
                                       trace=lambda event, *_: events.append(event))
    response = SimpleNamespace(result=[AIMessage(content="incomplete", response_metadata={"finish_reason": reason})])
    with pytest.raises(ModelOutputTruncatedError):
        middleware.wrap_model_call(SimpleNamespace(messages=[], tools=[]), lambda _: response)
    assert "model.truncated" in events


def test_complete_decision_is_preserved():
    from types import SimpleNamespace
    from app.agent_runtime.execution import ExecutionBudget, SharedBudgetMiddleware
    middleware = SharedBudgetMiddleware(ExecutionBudget(model_limit=5, tool_limit=10))
    response = SimpleNamespace(result=[AIMessage(content="complete", response_metadata={"finish_reason": "stop"})])
    assert middleware.wrap_model_call(SimpleNamespace(messages=[], tools=[]), lambda _: response) is response


def test_exact_offloaded_record_is_included_once_without_truncating_sql():
    import json
    sql='WITH src AS (SELECT "Mixed.Column" FROM DB.S.T) SELECT * FROM src'
    body=json.dumps({'sql':sql,'evidence_refs':['e1']})
    result=model_adapter.normalize_cortex_tool_history([
        ToolMessage(content=body,tool_call_id='a'),
        ToolMessage(content='   1  '+body,tool_call_id='b'),
        ToolMessage(content=json.dumps({'sql':sql+' LIMIT 5','evidence_refs':['e2']}),tool_call_id='c')])
    assert sum(body in str(m.content) for m in result)==1
    assert 'Repeated complete' in result[1].content
    assert 'LIMIT 5' in result[2].content


def test_failed_tool_result_is_not_replayed_as_verified_evidence():
    result=model_adapter.normalize_cortex_tool_history([
        ToolMessage(content='{"status":"denied","summary":"Outside source scope"}',tool_call_id='a'),
        ToolMessage(content='Required SQL argument is missing',status='error',tool_call_id='b')])
    assert all('Unsuccessful tool result' in m.content for m in result)


def test_legacy_clipped_pages_are_marked_incomplete_and_not_duplicated():
    clipped='   1  {"records":['+'x'*79900+'[Use appropriate formatting tools to split long lines.]'
    result=model_adapter.normalize_cortex_tool_history([
        ToolMessage(content=clipped,name='read_file',tool_call_id='a'),
        ToolMessage(content=clipped,name='read_file',tool_call_id='b')])
    assert result[0].content.startswith('[Incomplete tool page;')
    assert len(result[1].content)<200


def test_native_sse_interleaved_tool_arguments_are_assembled_by_identity():
    import json
    import httpx
    def call(index, name=None, args='', identity=None):
        return {'index':index,'id':identity,'type':'function','function':{'name':name,'arguments':args}}
    deltas=[
        [call(0,'inspect_objects','', 'first'),call(1,'execute_read_only_sql','', 'second')],
        [call(1,args='{"sql":"SELECT '),call(0,args='{"tables":["DB.S.T"]}')],
        [call(1,args='1"}')],
    ]
    chunks=[{'id':'reply','model':'test','choices':[{'index':0,'delta':{'tool_calls':d},'finish_reason':None}]} for d in deltas]
    chunks.append({'id':'reply','model':'test','choices':[{'index':0,'delta':{},'finish_reason':'tool_calls'}]})
    body=''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n'
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/event-stream'},text=body))) as client:
        model=model_adapter.SnowflakeCortexChatOpenAI(model='test',api_key='test',http_client=client,base_url='https://example.test/v1',max_retries=0)
        merged=None
        for chunk in model.stream([HumanMessage(content='test')]):
            merged=chunk if merged is None else merged+chunk
    assert [(c['id'],c['args']) for c in merged.tool_calls]==[
        ('first',{'tables':['DB.S.T']}),('second',{'sql':'SELECT 1'})]
    assert not merged.invalid_tool_calls


def test_interrupted_native_tool_stream_reports_counters_without_arguments():
    import json
    import httpx
    from app.agent_runtime.execution import model_failure_diagnostics
    class Broken(httpx.SyncByteStream):
        def __iter__(self):
            for call in [
                {'index':0,'id':'call','type':'function','function':{'name':'validate_migration_plan','arguments':''}},
                {'index':0,'function':{'arguments':'{"plan":{"private":"secret'}}]:
                yield ('data: '+json.dumps({'id':'r','model':'test','choices':[{'index':0,'delta':{'tool_calls':[call]},'finish_reason':None}]})+'\n\n').encode()
            raise httpx.ReadTimeout('private provider detail')
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/event-stream'},stream=Broken()))) as client:
        model=model_adapter.SnowflakeCortexChatOpenAI(model='test',api_key='test',http_client=client,base_url='https://example.test/v1',max_retries=0)
        with pytest.raises(httpx.ReadTimeout) as failure:
            list(model.stream([HumanMessage(content='test')]))
    diagnostics=model_failure_diagnostics(failure.value)
    assert diagnostics['stream']['tool_chunks']==2
    assert diagnostics['stream']['argument_characters']>0
    assert 'secret' not in str(diagnostics) and 'private provider detail' not in str(diagnostics)
