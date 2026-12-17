import json
from types import SimpleNamespace

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from app.agent_runtime.deepagents_runtime import DeepAgentsRuntime
from app.agent_runtime.execution import ExecutionBudget
from app.agent_runtime.interface import RuntimeInvocation
from app.agent_runs.models import EffortLevel, ToolResult
from app.migration_workflow.graph import build_migration_graph


class Model(FakeMessagesListChatModel):
    def bind_tools(self,tools,**kwargs):
        return self


def test_real_tool_middleware_offloads_complete_pageable_json():
    payload={'prepared_plan_ref':'current','records':[{'id':i,'sql':'SELECT "Quoted.Column" FROM DB.S.T','description':'semantic evidence '*20} for i in range(1000)]}
    workbench=SimpleNamespace(search_workbench_rag=lambda *a,**k:ToolResult(status='succeeded',summary='Retained complete evidence',data=payload))
    model=Model(responses=[AIMessage(content='',tool_calls=[{'id':'large-evidence','name':'workbench_rag','args':{'query':'Loan Income'}}]),
                           AIMessage(content='[FINAL] The retained evidence is available.')])
    runtime=DeepAgentsRuntime(model=model,migration_graph=build_migration_graph(),workbench=workbench,
                             budget=ExecutionBudget(model_limit=8,tool_limit=10))
    result=runtime.invoke(RuntimeInvocation(run_id='paging',thread_id='paging',prompt='Summarize Workbench knowledge.',effort=EffortLevel.MEDIUM,
        workflow_input={'page_context':{'continuation_kind':'READ_ONLY_QA'},'app_user_id':'u','effective_role':'ROLE'}))
    files=result.workflow_state.get('files') or {}
    records=[file for path,file in files.items() if 'large-evidence' in path]
    assert records, list(files)
    raw=records[0]['content']
    content=raw if isinstance(raw,str) else '\n'.join(raw)
    assert json.loads(content)['data']==payload
    assert max(map(len,content.splitlines()))<80000
