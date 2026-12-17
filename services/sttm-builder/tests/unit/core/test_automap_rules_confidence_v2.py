import asyncio
import json
from types import SimpleNamespace
import pytest
from tests.test_automap_fast_transport import harness as transport_harness
from tests.unit.core.test_automap_guarded_specialist import setup, rules
from app.core.automap_rule_handoff import rule_route, definition_hash
from app.core.automap_row_candidates import score_candidate
from app.schema.sttm_builder import AttributeMapping, STTMBuilderEnvelopeRequest, MappingCandidate
from tests.unit.core.test_automap_fast_context import fast_payload, unpack


def draft_request(req):
    from app.core.automap_batch import freeze_fast_handoff
    req.meta['automap_generation_policy'] = 'draft-v3'
    req.meta['automap_rules_policy'] = 'rules-v2'
    req.meta['_automap_fast_handoff'] = freeze_fast_handoff(req)
    return req


@pytest.mark.parametrize('label', ['direct', 'unresolved', 'complex'])
def test_nl_rule_mislabeled_still_runs_specialist_with_identity(transport_harness, label):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req = draft_request(req)
    source = json.loads(source)
    item = source['data']['result']['mappings']['NAME0']
    item.update(transformation_classification=label, preprocessing_nl_rule='Trim surrounding whitespace',
                rule_intent={'description': 'Trim whitespace', 'required_columns': ['a.X47']})
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = json.dumps(source)
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            selected = packet['data']['attributes'][0]['selected_mapping']
            assert selected['transformation_classification'] == 'complex'
            answer = json.loads(rules('NAME0'))
            answer['data']['result']['rules'][0]['rule_candidate_id'] = selected['rule_candidate_id']
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.preprocessing_rule == 'TRIM(a.X47)'
    assert mapping.rule_stage == 'rule_complete'
    assert mapping.confidence_score > 0
    assert mapping.confidence_policy_version == 'evidence-v1'
    assert models[0]._stage_calls['transformation_rule'] == 1, final.meta.get('transformation_stage')
    assert all(slot['STATE'] == 'FREE' for slot in h.database.slots)


@pytest.mark.parametrize('expression', ["CASE WHEN $FirmFlag = 'Y' THEN $FirmName ELSE 'Other' END", "CASE WHEN a.X47 IS NULL THEN $FirmName ELSE a.X47 END", "UPPER(a.X47)"])
def test_custom_expression_routes_even_when_labeled_direct(expression):
    mapping = AttributeMapping(source_attributes=[] if 'a.X47' not in expression else ['a.X47'], confidence_score=.5,
        preprocessing_rule=expression, transformation_classification='direct', preprocessing_rule_type='Direct')
    assert rule_route(mapping)[0] == 'rule_pending'


def test_unchanged_completed_rule_skips_but_edit_invalidates_receipt():
    mapping = AttributeMapping(source_attributes=['a.X47'], confidence_score=.5, preprocessing_rule='TRIM(a.X47)', rule_stage='rule_complete')
    mapping.rule_definition_hash = definition_hash(mapping)
    assert rule_route(mapping)[0] == 'rule_complete'
    mapping.preprocessing_rule = 'UPPER(a.X47)'
    assert rule_route(mapping)[0] == 'rule_pending'


@pytest.mark.parametrize('model_score', [None, 0, .98])
def test_calculated_score_positive_and_idempotent_even_without_model_score(model_score):
    payload = fast_payload(1)
    payload['meta']['automap_generation_policy'] = 'draft-v3'
    payload['meta']['automap_rules_policy'] = 'rules-v2'
    req = STTMBuilderEnvelopeRequest.model_validate(payload)
    candidate = MappingCandidate(source_attributes=['a.X47'], source_dependencies=['a.X47'], confidence_score=model_score or 0,
        original_confidence_score=model_score, preprocessing_rule_type='Direct', validation_status='valid',
        decision_basis={'citations': ['src:a.X47']})
    first = score_candidate(candidate, [], req=req, target='NAME0')
    second = score_candidate(first, [], req=req, target='NAME0')
    assert first.confidence_score == second.confidence_score > 0
    assert first.original_confidence_score == model_score
    assert first.confidence_provenance == second.confidence_provenance
    assert first.confidence_policy_version == 'evidence-v1'


def test_no_supported_proposal_has_zero_score():
    payload = fast_payload(1); payload['meta']['automap_generation_policy'] = 'draft-v3'
    payload['meta']['automap_rules_policy'] = 'rules-v2'
    req = STTMBuilderEnvelopeRequest.model_validate(payload)
    candidate = MappingCandidate(source_attributes=[], confidence_score=.99, original_confidence_score=.99)
    assert score_candidate(candidate, [], req=req, target='NAME0').confidence_score == 0


@pytest.mark.parametrize('score', [None, 'missing', 0.87])
def test_real_source_response_missing_or_malformed_confidence_keeps_direct_definition(transport_harness, score):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req = draft_request(req)
    source = json.loads(source)
    item = source['data']['result']['mappings']['NAME0']
    item.update(preprocessing_rule_type='Direct', transformation_classification='direct')
    if score is None:
        item.pop('confidence_score')
    else:
        item['confidence_score'] = score
    h.state.answer = json.dumps(source)
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    candidate = final.result.mappings['NAME0'].candidates[0]
    assert candidate.source_attributes == ['a.X47']
    assert candidate.confidence_score > 0
    assert candidate.confidence_provenance['score_source'] == ('model_with_backend_caps' if isinstance(score, float) else 'backend_evidence_fallback')
    assert models[0]._stage_calls['transformation_rule'] == 0


def test_wrong_candidate_rule_never_receives_completed_receipt(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req = draft_request(req)
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = source
        else:
            answer = json.loads(rules('NAME0'))
            answer['data']['result']['rules'][0]['rule_candidate_id'] = 'wrong-candidate'
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    assert final.result.mappings['NAME0'].rule_stage != 'rule_complete'
    assert not final.result.mappings['NAME0'].rule_definition_hash


def test_source_scheduling_reserves_calls_without_stopping_rule_runtime(transport_harness):
    import time
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req = draft_request(req)
    h.state.answer = source
    # Create the runtime through the actual public worker flow.
    asyncio.run(builder.invoke_auto_map_parallel(req))
    runtime = models[0]
    runtime._source_schedule_deadline = time.monotonic() - 1
    with pytest.raises(TimeoutError, match='reserved'):
        runtime.run([], runtime.next_call_index, stage='source_mapping')
    assert not runtime._stop.is_set()
    runtime.check_active()


def test_value_only_case_runs_specialist_without_fake_source_column(transport_harness):
    from app.schema.sttm_builder import ValueBinding
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req.context.relation_graph.value_bindings = [ValueBinding(binding_id='prefix', value='$FirmPrefix',
        resolved_value='TEST-', data_type='VARCHAR', allow_project_specific_value=True, is_placeholder=True)]
    from app.core.automap_policy import preparation_hash
    req.context.prepared_context_hash = preparation_hash(req.context)
    req = draft_request(req)
    source = json.loads(source)
    source['data']['result']['mappings']['NAME0'] = {'source_attributes': [], 'source_dependencies': [],
        'value_binding_ids': ['prefix'], 'confidence_score': .8, 'preprocessing_rule_type': 'Custom',
        'transformation_classification': 'complex', 'mapping_mode': 'source',
        'rule_intent': {'description': "CASE WHEN $FirmPrefix = 'TEST-' THEN 'Test firm' ELSE 'Other' END"},
        'decision_basis': {'citations': ['val:$FirmPrefix']}}
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = json.dumps(source)
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            selected = packet['data']['attributes'][0]['selected_mapping']
            h.state.answer = json.dumps({'agent': 'AGT_TRANSFORMATION_RULE', 'data': {'result': {'rules': [{
                'target_attribute': 'NAME0', 'rule_candidate_id': selected['rule_candidate_id'],
                'rule': "CASE WHEN $FirmPrefix = 'TEST-' THEN 'Test firm' ELSE 'Other' END",
                'source_dependencies': [], 'value_binding_ids': ['prefix'], 'confidence_score': .9}]}}})
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.rule_stage == 'rule_complete', json.dumps(final.meta.get('transformation_stage'))
    assert mapping.source_attributes == []
    assert mapping.value_binding_ids == ['$FirmPrefix']
    assert mapping.preprocessing_rule.startswith('CASE ')
    assert mapping.confidence_score > 0
    assert models[0]._stage_calls['transformation_rule'] == 1


@pytest.mark.parametrize('description,expected', [('Intentionally SQL NULL; no owner lookup', 'NULL'), ('Owner name from available evidence', None)])
def test_json_null_constant_only_becomes_sql_null_with_explicit_support(transport_harness, description, expected):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req.data.attributes[0].target_description = description
    req = draft_request(req)
    source = json.loads(source)
    source['data']['result']['mappings']['NAME0'] = {'source_attributes': [], 'source_dependencies': [],
        'mapping_mode': 'constant', 'constant_value': None, 'confidence_score': .9, 'transformation_classification': 'value'}
    h.state.answer = json.dumps(source)
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.constant_value == expected
    if expected:
        assert mapping.candidates[0].validation_status == 'valid'
        assert mapping.confidence_score > 0
        assert mapping.rule_stage == 'value'
    else:
        assert mapping.confidence_score == 0
    assert models[0]._stage_calls['transformation_rule'] == 0


def test_rule_receipt_changes_with_current_firm_values():
    from app.schema.sttm_builder import ValueBinding
    req = STTMBuilderEnvelopeRequest.model_validate(fast_payload())
    req.context.relation_graph.value_bindings = [ValueBinding(binding_id='prefix', value='$FirmPrefix', resolved_value='A')]
    mapping = AttributeMapping(source_attributes=[], confidence_score=.8, preprocessing_rule="UPPER($FirmPrefix)", rule_stage='rule_complete')
    mapping.rule_definition_hash = definition_hash(mapping, req.context)
    assert rule_route(mapping, req.context)[0] == 'rule_complete'
    req.context.relation_graph.value_bindings[0].resolved_value = 'B'
    assert rule_route(mapping, req.context)[0] == 'rule_pending'


def test_partial_specialist_response_keeps_valid_sibling_through_failed_repair(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 2)
    from tests.unit.core.test_automap_fast_batch import prepared_request
    req = draft_request(prepared_request(req.model_dump(mode='json')))
    posts = []
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = source
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            posts.append(packet)
            if len(posts) == 1:
                answer = json.loads(rules('NAME0', 'NAME1'))
                answer['data']['status'] = 'needs_input'
                for rule in answer['data']['result']['rules']:
                    rule['rule_candidate_id'] = next(item['selected_mapping']['rule_candidate_id'] for item in packet['data']['attributes'] if item['target_attribute'] == rule['target_attribute'])
                answer['data']['result']['rules'][1]['rule'] = None
                h.state.answer = json.dumps(answer)
            else:
                h.state.mode = 'timeout'
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    assert final.result.mappings['NAME0'].rule_stage == 'rule_complete'
    assert final.result.mappings['NAME0'].preprocessing_rule == 'TRIM(a.X47)'
    assert final.result.mappings['NAME1'].rule_stage != 'rule_complete'
    assert len(posts) == 2
    assert len(posts[1]['data']['attributes']) == 1


def test_new_fast_requests_use_the_same_protocol_with_or_without_resolution_mode():
    from app.core.auto_mapping_proxy import AutoMappingProxyClient
    from app.core.config import Settings
    req = STTMBuilderEnvelopeRequest.model_validate(fast_payload())
    req.context.project_id = '1'
    settings = Settings(_env_file=None, AUTOMAP_FAST_PATH_V1=True, AUTOMAP_FAST_PROJECT_IDS='*')
    proxy = AutoMappingProxyClient(settings)
    req.meta['auto_map_resolution_mode'] = 'preserve_and_complete'
    accepted = proxy._accept_resolution(req)
    assert accepted.meta['automap_rules_policy'] == 'rules-v2'
    req.meta.pop('auto_map_resolution_mode')
    req.meta['automap_rules_policy'] = 'rules-v2'
    legacy = proxy._accept_resolution(req)
    assert legacy.meta['automap_rules_policy'] == 'rules-v2'
    assert legacy.meta['automap_generation_policy'] == 'draft-v3'


def test_source_scheduling_excludes_already_budgeted_admission_queue_time(transport_harness):
    from unittest.mock import Mock
    import time
    h=transport_harness
    builder,models,req,source=setup(h,1);req=draft_request(req);h.state.answer=source
    asyncio.run(builder.invoke_auto_map_parallel(req))
    runtime=models[0]
    runtime._source_schedule_deadline=time.monotonic()-1
    next(iter(runtime._requests.values())).runtime_trace.capacity_wait_seconds=3
    original=runtime._lock;runtime._lock=Mock();runtime._lock.acquire.return_value=False
    try:
        with pytest.raises(ValueError,match='one operation'):
            runtime.run([],runtime.next_call_index,stage='source_mapping')
    finally:runtime._lock=original
    assert not runtime._stop.is_set()


def test_optional_uncited_history_claim_does_not_block_executable_draft():
    from app.core.automap_rule_handoff import review_optional_history_claims
    mapping=AttributeMapping(confidence_score=.95,source_attributes=['src.NAME'],preprocessing_rule='TRIM(src.NAME)',
        pattern_decision='adapt_pattern',precedent_decision='accept_precedent')
    review_optional_history_claims(mapping,recipe_ids={'available-recipe'},precedent_ids=set())
    assert mapping.preprocessing_rule=='TRIM(src.NAME)'
    assert mapping.pattern_decision==mapping.precedent_decision=='unresolved'
    assert mapping.used_learning_ids==[]  # no invented attribution
    assert mapping.decision_basis['history_review_required']
    option=MappingCandidate.model_validate({**mapping.model_dump(),'candidate_id':'draft','confidence_score':.95,'original_confidence_score':.95,'validation_status':'valid'})
    scored=score_candidate(option,[])
    assert 0 < scored.adjusted_confidence_score <= .79


def test_valid_history_citations_and_required_override_decisions_are_preserved():
    from app.core.automap_rule_handoff import review_optional_history_claims
    mapping=AttributeMapping(confidence_score=.95,source_attributes=['src.NAME'],used_learning_ids=['recipe'],pattern_decision='adapt_pattern',
        precedent_decision='accept_precedent',precedent_mapping_id='linked')
    review_optional_history_claims(mapping,recipe_ids={'recipe'},precedent_ids={'linked'})
    assert mapping.pattern_decision=='adapt_pattern' and mapping.precedent_decision=='accept_precedent'
    mapping.pattern_decision='override_pattern';mapping.precedent_decision='override_precedent'
    review_optional_history_claims(mapping,recipe_ids=set(),precedent_ids=set())
    assert mapping.pattern_decision=='override_pattern' and mapping.precedent_decision=='override_precedent'


def test_optional_history_attribution_does_not_trigger_an_extra_rule_repair(transport_harness):
    h=transport_harness;builder,models,req,source=setup(h,1);req=draft_request(req)
    source=json.loads(source)
    mapping=source['data']['result']['mappings']['NAME0']
    mapping.update(pattern_decision='adapt_pattern',precedent_decision='accept_precedent',used_learning_ids=[])
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:h.state.answer=json.dumps(source)
        else:
            packet=unpack(json.loads(outgoing.content)['messages'])
            answer=json.loads(rules('NAME0'))
            answer['data']['result']['rules'][0]['rule_candidate_id']=packet['data']['attributes'][0]['selected_mapping']['rule_candidate_id']
            h.state.answer=json.dumps(answer)
    h.state.hook=hook
    final=asyncio.run(builder.invoke_auto_map_parallel(req))
    row=final.result.mappings['NAME0']
    assert row.rule_stage=='rule_complete'
    assert row.decision_basis['history_review_required']
    assert models[0]._stage_calls['transformation_rule']==1


def test_backend_recipe_match_is_exact_authorized_and_keeps_attribution_separate():
    from app.core.automap_rule_handoff import match_retrieved_recipe
    from app.schema.sttm_builder import STTMBuilderContext,RelationGraphContext,RelationNode,RelationNodeKind
    context=STTMBuilderContext(relation_graph=RelationGraphContext(nodes=[RelationNode(relation_id='cte',kind=RelationNodeKind.DERIVED_SOURCE,
        alias='cte_src',original_cte_name='src',output_columns=[{'name':'NAME','data_type':'VARCHAR'}])]))
    pattern={'pattern_id':'recipe','validation_status':'validated','mapping_recipe':{'expression':"$FirmPrefix || COALESCE(TRIM(src.NAME), 'Unknown')"}}
    store=SimpleNamespace(recipe_ids=lambda target:{'recipe'},evidence_ids=lambda target:{'recipe'},
        evidence={'DISPLAY_NAME':{'canonical_target_mapping_patterns':[{'pattern':pattern,'applicable':True}]}})
    row=AttributeMapping(confidence_score=.8,source_attributes=['cte_src.NAME'],preprocessing_rule="$FirmPrefix || COALESCE(TRIM(cte_src.\"NAME\"), 'Unknown')")
    match_retrieved_recipe(row,store,'DISPLAY_NAME',context)
    assert row.used_learning_ids==['recipe'] and row.decision_basis['backend_matched_recipe_ids']==['recipe']
    row=row.model_copy(update={'used_learning_ids':[],'decision_basis':{},'preprocessing_rule':"$FirmPrefix || COALESCE(TRIM(cte_src.NAME), 'Different')"})
    match_retrieved_recipe(row,store,'DISPLAY_NAME',context)
    assert row.used_learning_ids==[]
    store.evidence_ids=lambda target:set()
    row.preprocessing_rule=pattern['mapping_recipe']['expression']
    match_retrieved_recipe(row,store,'DISPLAY_NAME',context)
    assert row.used_learning_ids==[]



def test_fast_subdivision_shares_call_allowance_and_preserves_siblings(transport_harness, monkeypatch):
    from app.core.automap_fast_context import FastContextPlan, FastContextBudgetError
    from tests.unit.core.test_automap_fast_context import unpack
    builder, models, req, source = setup(transport_harness, 4)
    req = draft_request(req)
    original = FastContextPlan.messages
    calls = []
    def only_single(plan, results, **kwargs):
        if len(kwargs.get('targets') or plan.store.targets) > 1:
            raise FastContextBudgetError(plan, [{'role':'user','content':[{'type':'text','text':'x'*190000}]}], mandatory=False)
        return original(plan, results, **kwargs)
    monkeypatch.setattr(FastContextPlan, 'messages', only_single)
    def hook(outgoing):
        packet=unpack(json.loads(outgoing.content)['messages'])
        names=[item['target_attribute'] for item in packet['data']['attributes']]
        calls.append(names)
        transport_harness.state.answer=json.dumps({'agent':'AGT_SOURCE_MAPPING','data':{'result':{'mappings':{
            name:{'source_attributes':['a.X47'],'source_dependencies':['a.X47'],'confidence_score':.8,
                'transformation_classification':'direct','preprocessing_rule_type':'Direct'} for name in names}}}})
    transport_harness.state.hook=hook
    final=asyncio.run(builder.invoke_auto_map_parallel(req))
    assert len(calls) == 3 and all(len(group)==1 for group in calls)
    assert len({name for group in calls for name in group})==3
    assert len(final.result.mappings)==4
    assert sum(bool(row.source_attributes) for row in final.result.mappings.values())==3
    untouched=[row for row in final.result.mappings.values() if not row.source_attributes]
    assert 'allowance' in untouched[0].unmatched_reason
    assert final.error is None


def test_preparation_error_isolates_target_without_replaying_model(transport_harness, monkeypatch):
    from tests.unit.core.test_automap_fast_context import unpack
    builder, models, req, source = setup(transport_harness, 2)
    req = draft_request(req)
    original = builder.project_agent_payload
    def project(request, settings, **kwargs):
        if request.data.intent.value == 'TRANSFORM' and any(item.target_attribute=='NAME0' for item in request.data.attributes):
            raise ValueError('Expected one exact column reference')
        return original(request, settings, **kwargs)
    monkeypatch.setattr(builder, 'project_agent_payload', project)
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            transport_harness.state.answer = source
        else:
            packet=unpack(json.loads(outgoing.content)['messages'])
            answer=json.loads(rules('NAME1'))
            answer['data']['result']['rules'][0]['rule_candidate_id']=packet['data']['attributes'][0]['selected_mapping']['rule_candidate_id']
            transport_harness.state.answer=json.dumps(answer)
    transport_harness.state.hook=hook
    final=asyncio.run(builder.invoke_auto_map_parallel(req))
    assert final.result.mappings['NAME1'].rule_stage=='rule_complete', {'stage':final.meta.get('transformation_stage'),'failures':final.meta.get('transformation_preparation_failures'),'reason':final.result.mappings['NAME1'].rule_stage_reason}
    assert final.result.mappings['NAME0'].rule_stage!='rule_complete'
    assert 'preparation failed' in final.result.mappings['NAME0'].rule_stage_reason
    assert models[0]._stage_calls['transformation_rule']==1
    assert final.meta['transformation_preparation_failures'][0]['targets']==['NAME0']


@pytest.mark.parametrize('description', [
    'Use the source value directly.', 'Use source value directly',
    'No transformation required.', 'No transformation is required.',
    'Copy the source value as is.',
])
def test_direct_identity_instructions_do_not_schedule_a_specialist(description):
    from app.schema.sttm_builder import AttributeMapping
    mapping = AttributeMapping(source_attributes=['a.ID'], confidence_score=.8, transformation_classification='direct',
        preprocessing_rule='Direct', preprocessing_rule_type='Direct', preprocessing_nl_rule=description)
    assert rule_route(mapping)[0] == 'direct'
    mapping.preprocessing_nl_rule = description + ' Then convert it to upper case.'
    assert rule_route(mapping)[0] == 'rule_pending'


@pytest.mark.parametrize('nl', [
    'Use the source UPDATED_TIME value directly; it is already TIMESTAMP_NTZ.',
    'Copy the source LOAN_UUID unchanged.', 'Map the source value as-is.',
])
def test_identity_narration_does_not_schedule_a_specialist(nl):
    mapping = AttributeMapping(source_attributes=['a.X47'], confidence_score=.8, preprocessing_rule='Direct',
        preprocessing_rule_type='Direct', preprocessing_nl_rule=nl, transformation_classification='direct')
    assert rule_route(mapping)[0] == 'direct'


@pytest.mark.parametrize('nl', ['Use the source value directly and round to two decimals.',
    'Copy the source directly then split the full name.', 'Map source directly and divide by 100.'])
def test_direct_narration_does_not_hide_a_real_custom_operation(nl):
    mapping = AttributeMapping(source_attributes=['a.X47'], confidence_score=.8, preprocessing_rule='Direct',
        preprocessing_rule_type='Direct', preprocessing_nl_rule=nl, transformation_classification='direct')
    assert rule_route(mapping)[0] == 'rule_pending'


def test_sql_null_value_with_direct_label_skips_specialist():
    mapping = AttributeMapping(source_attributes=[], confidence_score=.8, mapping_mode='constant', constant_value='NULL',
        preprocessing_rule='Direct', preprocessing_rule_type='Value',
        preprocessing_nl_rule='Use the SQL NULL constant value.', transformation_classification='value')
    assert rule_route(mapping)[0] == 'value'


def test_value_expression_still_requires_specialist_without_nl_intent():
    mapping = AttributeMapping(source_attributes=[], confidence_score=.8, mapping_mode='constant', constant_value="CASE WHEN $Flag='Y' THEN $Name ELSE NULL END",
        preprocessing_rule='Direct', preprocessing_rule_type='Value', transformation_classification='value')
    assert rule_route(mapping)[0] == 'rule_pending'


def test_specialist_can_use_other_admitted_recipe_without_redundant_repair(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    from app.core.automap_batch import freeze_fast_handoff
    recipe = {'pattern': {
        'target_contract': {'target_column': 'NAME0'}, 'pattern_id': 'specialist-recipe',
        'derived_dependencies': [{'sql_text': 'SELECT X47 FROM D.S.A ' * 160}],
    }}
    req = draft_request(req)
    discovery = {'NAME0': {'evidence': {'canonical_target_mapping_patterns': [recipe]},
        'available_evidence': {'canonical_target_mapping_patterns': [recipe]},
        'diagnostics': {'status': 'matched'}}}
    req.meta['_automap_fast_handoff'] = freeze_fast_handoff(req, discovery=discovery)
    posts = []
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = source
        else:
            posts.append(outgoing)
            packet = unpack(json.loads(outgoing.content)['messages'])
            selected = packet['data']['attributes'][0]['selected_mapping']
            answer = json.loads(rules('NAME0', evidence=['specialist-recipe']))
            answer['data']['result']['rules'][0]['rule_candidate_id'] = selected['rule_candidate_id']
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.rule_stage == 'rule_complete', json.dumps(final.meta.get('transformation_stage'))
    assert mapping.preprocessing_rule == 'TRIM(a.X47)'
    assert mapping.selected_candidate_id
    assert mapping.used_learning_ids == ['specialist-recipe']
    assert len(posts) == 1


def test_specialist_receives_original_user_requirements_and_repairs_source_label(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req.data.message = "For NAME0 return 'system' when X47 is 'Y', otherwise 'specialist'."
    from tests.unit.core.test_automap_fast_batch import prepared_request
    req = draft_request(prepared_request(req.model_dump(mode='json')))
    source = json.loads(source)
    source['data']['result']['mappings']['NAME0']['transformation_classification'] = 'derived'
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = json.dumps(source)
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            assert req.data.message in packet['data']['message']
            selected = packet['data']['attributes'][0]['selected_mapping']
            answer = json.loads(rules('NAME0'))
            rule = answer['data']['result']['rules'][0]
            rule.update(rule="CASE WHEN a.X47 = 'Y' THEN 'system' ELSE 'specialist' END",
                        rule_candidate_id=selected['rule_candidate_id'])
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.rule_stage == 'rule_complete'
    assert mapping.selected_candidate_id
    assert mapping.preprocessing_rule.startswith('CASE WHEN')
    selected = next(item for item in mapping.candidates if item.candidate_id == mapping.selected_candidate_id)
    assert selected.validation_status == 'valid'


def test_identical_specialist_expression_replaces_source_candidate_receipt(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req = draft_request(req)
    source = json.loads(source)
    item = source['data']['result']['mappings']['NAME0']
    item.update(transformation_classification='derived', preprocessing_rule='TRIM(a.X47)')
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = json.dumps(source)
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            selected = packet['data']['attributes'][0]['selected_mapping']
            answer = json.loads(rules('NAME0'))
            answer['data']['result']['rules'][0]['rule_candidate_id'] = selected['rule_candidate_id']
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.rule_stage == 'rule_complete'
    assert mapping.selected_candidate_id, mapping.model_dump()
    selected = next(item for item in mapping.candidates if item.candidate_id == mapping.selected_candidate_id)
    assert selected.rule_stage == 'rule_complete'
    assert selected.rule_definition_hash == mapping.rule_definition_hash


def test_large_original_requirements_remain_complete_in_specialist_packet(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    builder._settings = builder._settings.model_copy(update={
        'agent_outbound_message_max_chars':180000,'agent_outbound_message_max_bytes':180000})
    text = 'Trim the current source field and preserve NULLs. ' * 1400
    req.data.message = text
    from tests.unit.core.test_automap_fast_batch import prepared_request
    req = draft_request(prepared_request(req.model_dump(mode='json')))
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = source
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            assert text in packet['data']['message']
            selected = packet['data']['attributes'][0]['selected_mapping']
            answer = json.loads(rules('NAME0'))
            answer['data']['result']['rules'][0]['rule_candidate_id'] = selected['rule_candidate_id']
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    assert final.result.mappings['NAME0'].rule_stage == 'rule_complete', final.meta.get('transformation_stage')


def test_unverified_positive_history_does_not_repeat_valid_direct_source_work(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req = draft_request(req)
    source = json.loads(source)
    source['data']['result']['mappings']['NAME0'].update(preprocessing_rule_type='Direct',
        transformation_classification='direct',used_learning_ids=['invented-positive-attribution'],
        pattern_decision='accept_exact_precedent')
    h.state.answer = json.dumps(source)
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.selected_candidate_id
    assert mapping.source_attributes == ['a.X47']
    assert mapping.used_learning_ids == []
    assert mapping.decision_basis['historical_attribution_verified'] is False
    assert mapping.confidence_score > 0
    assert models[0]._stage_calls['source_mapping'] == 1
    assert models[0]._stage_calls['transformation_rule'] == 0


def test_optional_attribution_cleanup_never_removes_correction_overrides():
    from app.core.automap_rule_handoff import discard_unverified_positive_attributions
    mapping = AttributeMapping(source_attributes=['a.X47'],confidence_score=.8,
        used_learning_ids=['unverified'],override_evidence=['required-correction'])
    discard_unverified_positive_attributions(mapping,allowed_ids=set())
    assert mapping.used_learning_ids == []
    assert mapping.override_evidence == ['required-correction']


def test_specialist_unverified_history_does_not_withhold_checked_current_expression(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req.data.message = 'Trim surrounding whitespace from the selected NAME0 source column.'
    from tests.unit.core.test_automap_fast_batch import prepared_request
    req = draft_request(prepared_request(req.model_dump(mode='json')))
    source = json.loads(source)
    source['data']['result']['mappings']['NAME0'].update(
        transformation_classification='complex', preprocessing_nl_rule='Trim surrounding whitespace',
        rule_intent={'description': 'Trim whitespace', 'required_columns': ['a.X47']})
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = json.dumps(source)
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            selected = packet['data']['attributes'][0]['selected_mapping']
            answer = json.loads(rules('NAME0'))
            rule = answer['data']['result']['rules'][0]
            rule.update(rule_candidate_id=selected['rule_candidate_id'], learning_evidence=['tmp_unverified_history'],
                override_evidence=['User requirement: ' + req.data.message])
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert mapping.rule_stage == 'rule_complete'
    assert mapping.preprocessing_rule == 'TRIM(a.X47)'
    assert 'tmp_unverified_history' not in mapping.used_learning_ids
    assert mapping.decision_basis['historical_attribution_verified'] is False
    assert models[0]._stage_calls['transformation_rule'] == 1
    assert mapping.confidence_score > 0


def test_specialist_attribution_normalization_preserves_real_override_authorization():
    from app.core.automap_rule_handoff import normalize_rule_attributions
    from app.schema.sttm_builder import TransformationRule
    rule = TransformationRule(target_attribute='T', rule='TRIM(a.X47)',
        learning_evidence=['approved', 'foreign'],
        override_evidence=['required-correction', 'User requirement: invent an unsupported business default'])
    assert normalize_rule_attributions(rule, allowed_ids={'approved', 'required-correction'},
        current_requirements='Use current selected columns without defaulting missing values.') == 2
    assert rule.learning_evidence == ['approved']
    assert rule.override_evidence == ['required-correction']


def test_current_only_rule_does_not_need_repair_for_an_invented_positive_override_id():
    from app.core.automap_rule_handoff import normalize_rule_attributions
    from app.schema.sttm_builder import TransformationRule
    rule = TransformationRule(target_attribute='T', rule='TRIM(a.X47)', override_evidence=['made-up-requirement'])
    assert normalize_rule_attributions(rule, allowed_ids=set(), current_requirements='Trim the current source.') == 1
    assert rule.override_evidence == []


def test_direct_labeled_custom_expression_does_not_consume_source_repair_or_keep_stale_capture(transport_harness):
    h = transport_harness
    builder, models, req, source = setup(h, 1)
    req = draft_request(req)
    source = json.loads(source)
    source['data']['result']['mappings']['NAME0'].update(
        transformation_classification='direct', preprocessing_rule_type='Direct',
        preprocessing_rule='CAST(a.X47 / 100.0 AS FLOAT)',
        rule_intent={'description': 'Convert cents to dollars', 'required_columns': ['a.X47']})
    def hook(outgoing):
        if 'AGT_SOURCE_MAPPING' in outgoing.url.path:
            h.state.answer = json.dumps(source)
        else:
            packet = unpack(json.loads(outgoing.content)['messages'])
            selected = packet['data']['attributes'][0]['selected_mapping']
            answer = json.loads(rules('NAME0'))
            answer['data']['result']['rules'][0].update(
                rule='CAST(a.X47 / 100.0 AS FLOAT)', rule_candidate_id=selected['rule_candidate_id'])
            h.state.answer = json.dumps(answer)
    h.state.hook = hook
    final = asyncio.run(builder.invoke_auto_map_parallel(req))
    mapping = final.result.mappings['NAME0']
    assert models[0]._stage_calls['source_mapping'] == 1
    assert models[0]._stage_calls['transformation_rule'] == 1
    assert mapping.rule_stage == 'rule_complete'
    assert mapping.selected_candidate_id
    option = next(c for c in mapping.candidates if c.candidate_id == mapping.selected_candidate_id)
    assert option.validation_status == 'valid'
    assert not any(i.code == 'capture_validation' and i.severity == 'error' for i in option.scoring_issues)
    # Repeat delivery/reopen can carry an old unresolved projection of this
    # exact completed definition. The server receipt, identity and current
    # compiler checks must recover it without another model request.
    mapping.transformation_classification = 'unresolved'
    mapping.selected_candidate_id = None
    from app.core.automap_row_candidates import validate_row_candidates
    replay = validate_row_candidates(builder, req, final)
    restored = replay.result.mappings['NAME0']
    assert restored.selected_candidate_id
    assert restored.transformation_classification == 'complex'
    assert restored.rule_stage == 'rule_complete'
    assert models[0]._stage_calls['transformation_rule'] == 1
