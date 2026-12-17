from copy import deepcopy
from app.agent_runs.question_policy import question_issues


def choice():
    return {'subject':'source','selected_value':'DB.S.CURRENT','selected_label':'Current source',
            'rationale':'Contains the current effective record.', 'evidence_ids':['contract:current'],
            'confidence':.6,'score_margin':.1,'recommended':True,
            'question':'Which population should the draft use?',
            'alternatives':[{'value':'DB.S.HISTORY','label':'Historical versions',
                             'description':'Includes prior effective records.', 'evidence_ids':['contract:history']}]}


def test_researched_ambiguous_choice_is_allowed_without_forcing_free_text():
    assert question_issues(choice()) == []


def test_confident_selection_needs_no_question():
    assert question_issues({'confidence':.95,'score_margin':.5,'selected_value':'DB.S.CURRENT'}) == []


def test_free_text_cannot_replace_researched_choices():
    d=choice();d.update(alternatives=[], allow_free_text=True)
    assert any('two or three concrete' in issue for issue in question_issues(d))


def test_random_or_unexplained_alternative_is_rejected():
    d=choice();d['alternatives'][0].update(evidence_ids=[],description='')
    issues=question_issues(d)
    assert any('evidence references' in issue for issue in issues)
    assert any('explanation' in issue for issue in issues)


def test_duplicate_choices_and_multiple_recommendations_are_rejected():
    d=choice();d['alternatives'][0].update(value=d['selected_value'],recommended=True)
    assert any('distinct' in issue for issue in question_issues(d))
    assert any('exactly one' in issue for issue in question_issues(d))


def test_missing_business_value_is_not_a_fake_option():
    d=choice();d['alternatives'][0]['value']='__provide_current__'
    assert any('unspecified typed value' in issue for issue in question_issues(d))


def test_actual_provider_plan_schema_describes_evidenced_options():
    from app.agent_runs.models import ToolResult
    from app.agent_runtime.execution import ExecutionBudget
    from app.agent_tools.capability_registry import CapabilityRegistry
    from langchain_core.utils.function_calling import convert_to_openai_tool
    registry=CapabilityRegistry(context_provider=lambda:{},workflow_executor=lambda *a:{},workbench=None,
                                budget=ExecutionBudget(model_limit=5,tool_limit=5))
    tool=next(t for t in registry.tools() if t.name=='validate_migration_plan')
    plan=convert_to_openai_tool(tool)['function']['parameters']['properties']['plan']
    option=plan['properties']['decisions']['items']['properties']['alternatives']['items']
    assert set(option['required'])=={'value','label','description','evidence_ids'}
    assert option['properties']['evidence_ids']['minItems']==1


def test_more_than_three_options_cannot_hide_the_recommendation_outside_the_visible_choices():
    d=choice();d['recommended']=False
    d['alternatives'] += [{'value':'DB.S.ARCHIVE','label':'Archive','description':'Old records',
                          'evidence_ids':['contract:archive']},
                         {'value':'DB.S.OTHER','label':'Other current population','description':'Separate current population',
                          'evidence_ids':['contract:other'],'recommended':True}]
    assert any('two or three' in issue for issue in question_issues(d))


def test_other_choice_researches_feedback_without_executing_it_as_a_binding():
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command
    from app.migration_workflow.graph import build_migration_graph
    decision=choice()
    state={'run_id':'other-choice','actor_user_id':'u','effective_role':'ROLE','prompt':'Plan the mapping',
           'authorized_target_scope':['DB.T.OUT'],'authorized_source_scope':['DB.S.CURRENT','DB.S.HISTORY'],
           'supervisor_plan':{'source_preparation':{'target_table':'DB.T.OUT','driving_source':'DB.S.CURRENT'},
                              'decisions':[decision]},'run_mode':'plan'}
    graph=build_migration_graph(checkpointer=InMemorySaver());config={'configurable':{'thread_id':'other-choice'}}
    first=graph.invoke(state,config=config)
    assert first['__interrupt__'][0].value['category']=='confidence_gate'
    result=graph.invoke(Command(resume={'decision':'other','feedback':'Use the current effective records from a verified account snapshot.'}),config=config)
    assert result['status']=='PLAN_REVISION_REQUIRED' and not result.get('project_id')
    assert result['plan_revision_request']['category']=='user_alternative'
    assert result['supervisor_plan']['source_preparation']['driving_source']=='DB.S.CURRENT'


def test_other_answer_is_stored_as_research_feedback_not_as_an_unverified_table():
    import json
    from app.agent_runs.models import AgentActor,ReviewChoice,RunCreateRequest,RunAnswerRequest
    from app.agent_runs.repository import InMemoryAgentRunRepository
    from app.agent_runs.service import AgentRunService
    repository=InMemoryAgentRunRepository();service=AgentRunService(repository)
    actor=AgentActor(user_id='u',effective_role='ADMIN',tenant_id='t')
    run=service.create_run(RunCreateRequest(prompt='Plan current or historical rows'),actor)
    item=service.create_question(run,category='confidence_gate',question='Which verified population?',
        safe_summary='Both contracts were inspected.',choices=[
            {'choice_id':'current','label':'Current records','description':'One effective row per customer.'},
            {'choice_id':'history','label':'History','description':'All effective versions.'}],allow_free_text=False,
        interrupt_id='interrupt',action_digest='digest',artifact_revision='1')
    # The service returns its review item; only the exact current checkpoint can resume.
    review=repository.list_review_items(run.run_id)[0]
    service.answer(run.run_id,RunAnswerRequest(review_item_id=review.review_item_id,choice_id='__other__',
        answer='Use the verified account snapshot instead.',interrupt_id=review.interrupt_id,
        action_digest=review.action_digest,artifact_revision=review.artifact_revision),actor)
    saved=repository.get_review_item(run.run_id,review.review_item_id)
    assert json.loads(saved.answer)=={'decision':'other','feedback':'Use the verified account snapshot instead.'}
    assert saved.selected_choice_id=='__other__'


def test_update_plan_preserves_structured_feedback_at_real_graph_boundary():
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command
    from app.migration_workflow.graph import build_migration_graph
    from app.agent_runtime.deepagents_runtime import _revision_request
    graph=build_migration_graph(checkpointer=InMemorySaver())
    config={"configurable":{"thread_id":"edit-current-plan"}}
    first=graph.invoke({"run_id":"edit-current-plan","actor_user_id":"u","effective_role":"ROLE",
        "prompt":"Plan current mapping","run_mode":"plan","authorized_target_scope":["DB.T.OUT"],
        "authorized_source_scope":["DB.S.CURRENT"],
        "supervisor_plan":{"source_preparation":{"target_table":"DB.T.OUT","driving_source":"DB.S.CURRENT"},
                           "decisions":[]}}, config=config)
    assert first["__interrupt__"][0].value["category"] == "plan_approval"
    edit=graph.invoke(Command(resume={"decision":"edit"}),config=config)
    assert edit["__interrupt__"][0].value["category"] == "plan_edit"
    result=graph.invoke(Command(resume={"feedback":"Keep current sources; retain every income row."}),config=config)
    request=_revision_request(result["plan_revision_request"])
    assert request == {"category":"user_plan_edit","feedback":"Keep current sources; retain every income row."}
    assert result["status"] == "PLAN_REVISION_REQUIRED"
    assert not result.get("approved_plan_hash") and not result.get("project_id")
