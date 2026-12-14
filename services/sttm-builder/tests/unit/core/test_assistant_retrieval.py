import pytest
from types import SimpleNamespace

from app.core.assistant_retrieval import scoped_context, retrieve_context, budget_messages
from app.core.agent_payload_budget import AgentPayloadBudgetError
from app.core.sttm_builder import STTMBuilderService


def test_exact_sections_are_request_scoped_and_source_is_unchanged():
    source = {'context': {'workspace_context': {'project_id': 'p', 'sttm_id': 'm'}, 'learning_context': {'rule': 'x' * 10000}}, 'data': {'message': 'question'}}
    projected, store = scoped_context(source)
    assert 'learning_context' not in projected['context']
    assert source['context']['learning_context']['rule'] == 'x' * 10000
    protocol = projected['context']['exact_context_retrieval']
    assert 'NOT a registered Snowflake tool' in protocol['protocol']
    assert protocol['response_template']['meta']['delegation']['snapshot_hash'] == store['snapshot_hash']
    key = 'context.learning_context'
    delegation = {'snapshot_hash': store['snapshot_hash'], 'section': key, 'section_hash': store['manifest'][key]['sha256'], 'start': 0, 'end': 1}
    assert retrieve_context(store, delegation, 20000)['data'] == source['context']['learning_context']
    other = {**source, 'context': {**source['context'], 'workspace_context': {'project_id': 'other'}}}
    _, other_store = scoped_context(other)
    with pytest.raises(ValueError, match='stale'):
        retrieve_context(other_store, delegation, 20000)
    with pytest.raises(AgentPayloadBudgetError):
        retrieve_context(store, delegation, 100)
    with pytest.raises(ValueError, match='bounded'):
        retrieve_context(store, {**delegation, 'end': -1}, 20000)


def test_tool_driven_context_keeps_project_constraints_and_indexes_local_ctes():
    from app.core.assistant_context import project_assistant_context
    learning = {
        'project_context': {'business_context': 'Use household grain'},
        'correction_history': [{'incorrect_rule': 'next_review', 'prevention_hint': 'Not a last review'}],
        'mandatory_negative_evidence': [{'negative_conditions': ['inactive household']}],
        'target_mapping_patterns': [{'rule': 'historical optional evidence'}],
    }
    source = {'data': {'intent': 'CHAT'}, 'context': {
        'learning_context': learning,
        'workspace_context': {'derived_sources': [{'id': 'local', 'name': 'Local CTE',
            'is_selected': False, 'sql_text': 'SELECT 1'}]},
        'relation_graph': {'value_bindings': [{'binding_id': 'value:test', 'value': 'private project value'}]},
    }}
    packet, store = scoped_context(project_assistant_context(source))
    assert packet['context']['learning_context']['project_context'] == learning['project_context']
    assert packet['context']['learning_context']['correction_history'] == learning['correction_history']
    assert packet['context']['learning_context']['mandatory_negative_evidence'] == learning['mandatory_negative_evidence']
    assert 'target_mapping_patterns' not in packet['context']['learning_context']
    assert store['sections']['context.learning_context'] == learning
    assert packet['context']['workspace_derived_source_index'][0]['is_selected'] is False
    assert packet['context']['workspace_derived_source_index'][0]['path'] == [0]
    assert packet['context']['relation_graph'] == source['context']['relation_graph']
    assert 'Search cannot recover unsaved' in packet['context']['assistant_evidence_policy']['workspace_details']


def test_budget_keeps_current_packet_exact_and_reports_omitted_history():
    current = {'role':'user','content':[{'type':'text','text':'exact current'}]}
    messages = [{'role':'assistant','content':[{'type':'text','text':'history' * 1000}]}, current]
    result = budget_messages(messages,max_chars=400,max_bytes=400)
    assert result[-1] == current
    assert 'omitted' in result[0]['content'][0]['text']
    with pytest.raises(AgentPayloadBudgetError):
        budget_messages([current], max_chars=1, max_bytes=1)


@pytest.mark.parametrize("intent", ["CHAT", "TRANSFORM"])
def test_large_chat_can_send_manifest_without_losing_current_bindings(intent):
    from app.core.config import Settings
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = Settings(_env_file=None)
    request = STTMBuilderEnvelopeRequest.model_validate({'operation':f'sttm.{intent.lower()}','data':{'intent':intent,'message':'Inspect selected mapping'},
        'context':{'relation_graph':{'nodes':[{'relation_id':'cte','alias':'cte','kind':'CTE','sql_text':'SELECT '+ 'x'*200000}]}}})
    import json
    packet = json.loads(service._build_agent_payload(request))
    assert packet['context']['exact_context_retrieval']['sections']['relation_sql:cte']['bytes'] > 200000
    assert packet['context']['relation_graph']['nodes'][0]['alias'] == 'cte'
    assert request.context.relation_graph.nodes[0].sql_text.endswith('x'*200000)


def test_factored_sql_is_offloaded_as_exact_pageable_text():
    from app.core.assistant_context import project_assistant_context
    sql = 'SELECT ' + 'x'*200000
    payload = {'context':{'workspace_context':{'mapping_sql':sql},'relation_graph':{'nodes':[{'relation_id':'cte','sql_text':sql}]}},'data':{'intent':'CHAT'}}
    projected, store = scoped_context(project_assistant_context(payload))
    assert 'context_value_dictionary' not in projected
    assert store['sections']['relation_sql:cte'] == sql
    assert 'relation_graph' not in projected['context']['workspace_context']


def test_uploaded_sql_parsed_model_is_pageable_without_losing_live_selection():
    import json
    from copy import deepcopy
    from app.core.assistant_context import project_assistant_context
    from app.core.config import Settings
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest, STTMAgentRequestEnvelope

    parsed_model = {'statements': [{'query_scopes': [
        {'scope_id': f'scope:{index}', 'sql_text': f'SELECT {index} AS ID ' + ' ' * 14000}
        for index in range(13)
    ]}]}
    request = STTMBuilderEnvelopeRequest.model_validate({
        'operation': 'sttm.chat',
        'data': {'intent': 'CHAT', 'message': 'Recommend the best derived sources for this selection'},
        'context': {'project_id': 'p', 'sttm_id': 'm',
            'relation_graph': {'nodes': [{'relation_id': 'cte:source', 'kind': 'CTE', 'alias': 'SOURCE',
                                         'sql_text': 'SELECT ID FROM BASE'}]},
            'workspace_context': {'project_id': 'p', 'sttm_id': 'm', 'surface': 'SOURCE_SELECTION',
                'conversation_history': [{'role': 'assistant', 'content': 'previous answer ' * 20000}],
                'auto_map_outcome': {'job_id': 'historical', 'mappings': {'ID': {'reason': 'old reason ' * 10000}}},
                'parsed_mapping_model': parsed_model, 'driving_relation_id': 'cte:source',
                'compiled_mapping_context_hash': json.dumps({'compiler_input': 'x' * 64000}),
                'relation_graph': {'nodes': [{'relation_id': 'saved:source', 'sql_text': 'y' * 55000}]},
                'derived_sources': [{'id': 'cte:source', 'name': 'SOURCE', 'is_selected': True}],
                'filters': {'filter_sql': 'ACTIVE = TRUE'},
                'mapping_rows': [{'id': 'row1', 'target_column': 'ID', 'expression': 'SOURCE.ID'}]}}
    })
    original = deepcopy(request.model_dump(mode='json'))
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = Settings(_env_file=None)
    packet = json.loads(service._build_agent_payload(request))
    workspace = packet['context']['workspace_context']
    assert workspace['driving_relation_id'] == 'cte:source'
    assert workspace['filters']['filter_sql'] == 'ACTIVE = TRUE'
    assert workspace['mapping_rows'][0]['expression'] == 'SOURCE.ID'
    assert 'parsed_mapping_model' not in workspace
    _, store = scoped_context(project_assistant_context(
        STTMAgentRequestEnvelope.from_builder_request(STTMBuilderService._with_intent_route(request)).model_dump(mode='json', exclude_none=True)))
    key = 'workspace.parsed_mapping_model'
    assert 'compiled_mapping_context_hash' not in workspace
    assert 'relation_graph' not in workspace
    assert packet['context']['relation_graph']['nodes'][0]['relation_id'] == 'cte:source'
    original_workspace = original['context']['workspace_context']
    assert store['sections']['workspace.compiled_mapping_context_hash'] == original_workspace['compiled_mapping_context_hash']
    assert store['sections']['workspace.relation_graph'] == original_workspace['relation_graph']
    assert store['sections']['workspace.conversation_history'] == original_workspace['conversation_history']
    assert store['sections']['workspace.auto_map_outcome'] == original_workspace['auto_map_outcome']
    assert 'conversation_history' not in workspace
    assert packet['context']['exact_context_retrieval']['snapshot_hash'] == store['snapshot_hash']
    result = retrieve_context(store, {'snapshot_hash': store['snapshot_hash'], 'section': key,
        'section_hash': store['manifest'][key]['sha256'], 'path': ['statements', 0, 'query_scopes'],
        'start': 12, 'end': 13}, 32768)
    assert result['data'] == [parsed_model['statements'][0]['query_scopes'][12]]
    assert request.model_dump(mode='json') == original
    budget_messages([{'role': 'user', 'content': [{'type': 'text', 'text': json.dumps(packet)}]}],
        max_chars=service._settings.agent_outbound_message_max_chars,
        max_bytes=service._settings.agent_outbound_message_max_bytes)


def test_nested_string_paging_and_notice_cannot_break_fitting_current_packet():
    _,store = scoped_context({'context':{'learning_context':{'rule':'x'*40000}}})
    key='context.learning_context'
    result=retrieve_context(store,{'snapshot_hash':store['snapshot_hash'],'section':key,'section_hash':store['manifest'][key]['sha256'],
        'path':['rule'],'start':0,'end':1000},2000)
    assert result['data'] == 'x'*1000
    assert result['complete'] is False
    current={'role':'user','content':[{'type':'text','text':'x'*220}]}
    assert budget_messages([{'role':'user','content':[{'text':'old'*1000}]},current],max_chars=400,max_bytes=400)[-1] == current


def test_retrieved_sections_have_no_dangling_cross_section_references():
    from app.core.assistant_context import project_assistant_context
    payload={'data':{'intent':'CHAT'},'context':{'learning_context':{'target_mapping_patterns':[{'rule':'exact'}]},
        'execution_context':{'target_mapping_patterns':[{'rule':'exact'}]}}}
    _,store=scoped_context(project_assistant_context(payload))
    assert store['sections']['context.execution_context']['target_mapping_patterns'] == [{'rule':'exact'}]


@pytest.mark.parametrize("intent", ["CHAT", "TRANSFORM"])
def test_orchestrator_retrieval_continues_with_exact_rule(monkeypatch, intent):
    import json
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest, STTMAgentRequestEnvelope
    from app.core.assistant_context import project_assistant_context
    request = STTMBuilderEnvelopeRequest.model_validate({'operation': f'sttm.{intent.lower()}', 'data': {'intent': intent, 'message': 'inspect SQL'},
        'context': {'workspace_context': {'project_id': 'p', 'mapping_sql': 'SELECT 1'}}})
    _, store = scoped_context(project_assistant_context(STTMAgentRequestEnvelope.from_builder_request(STTMBuilderService._with_intent_route(request)).model_dump(mode='json', exclude_none=True)))
    key = 'workspace.mapping_sql'
    delegation = {'tool':'WORKSPACE_CONTEXT','snapshot_hash':store['snapshot_hash'], 'section':key,
                  'section_hash':store['manifest'][key]['sha256'],'start':0,'end':8}
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace(agent_outbound_message_max_chars=120000,agent_outbound_message_max_bytes=131072)
    service._parse_chat_response = lambda text, payload: [None]*5 + [{'delegation': delegation} if text == 'retrieve' else {}]
    service._resolved_agent_name = lambda request: 'orchestrator'
    calls = []
    def run(messages, **kwargs):
        calls.append(json.loads(messages[0]['content'][0]['text']))
        return 'final', 'thread', {}
    service._agent = SimpleNamespace(run_detailed=run)
    assert service._continue_context_retrieval(request, 'retrieve', {}, None)[0] == 'final'
    assert calls[0]['retrieved_workspace_context'][0]['data'] == 'SELECT 1'
    assert len(calls) == 1


def test_invalid_agent_range_returns_explicit_error_without_content():
    import json
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest, STTMAgentRequestEnvelope
    from app.core.assistant_context import project_assistant_context

    request = STTMBuilderEnvelopeRequest.model_validate({
        'operation': 'sttm.chat', 'data': {'intent': 'CHAT', 'message': 'inspect SQL'},
        'context': {'workspace_context': {'mapping_sql': 'SELECT 1'}},
    })
    _, store = scoped_context(project_assistant_context(
        STTMAgentRequestEnvelope.from_builder_request(STTMBuilderService._with_intent_route(request)).model_dump(mode='json', exclude_none=True)))
    key = 'workspace.mapping_sql'
    delegation = {'tool': 'WORKSPACE_CONTEXT', 'snapshot_hash': store['snapshot_hash'],
                  'section': key, 'section_hash': store['manifest'][key]['sha256'], 'start': 0, 'end': 100}
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = SimpleNamespace(agent_outbound_message_max_chars=120000, agent_outbound_message_max_bytes=131072)
    service._parse_chat_response = lambda text, payload: [None]*5 + [{'delegation': delegation} if text == 'retrieve' else {}]
    service._resolved_agent_name = lambda request: 'orchestrator'
    packets = []
    def run(messages, **kwargs):
        packets.append(json.loads(messages[-1]['content'][0]['text']))
        return 'reported exact retrieval limit', 'thread', {}
    service._agent = SimpleNamespace(run_detailed=run)
    assert service._continue_context_retrieval(request, 'retrieve', {}, None)[0] == 'reported exact retrieval limit'
    result = packets[0]['retrieved_workspace_context'][0]
    assert result['error'] == 'INVALID_CONTEXT_REQUEST'
    assert 'data' not in result


def test_transform_retrieval_preserves_final_rule():
    import json
    from app.core.config import Settings
    from app.core.assistant_context import project_assistant_context
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest, STTMAgentRequestEnvelope
    request = STTMBuilderEnvelopeRequest.model_validate({
        'operation': 'sttm.transform', 'data': {'intent': 'TRANSFORM', 'message': 'Prefix ID'},
        'context': {'workspace_context': {'mapping_sql': 'SELECT 1'}},
    })
    service = STTMBuilderService.__new__(STTMBuilderService)
    service._settings = Settings(_env_file=None)
    _, store = scoped_context(project_assistant_context(
        STTMAgentRequestEnvelope.from_builder_request(service._with_intent_route(request)).model_dump(mode='json', exclude_none=True)))
    key = 'workspace.mapping_sql'
    delegation = {'tool': 'WORKSPACE_CONTEXT', 'snapshot_hash': store['snapshot_hash'],
                  'section': key, 'section_hash': store['manifest'][key]['sha256'], 'start': 0, 'end': 8}
    rule = '$LegacyHHcPrefix || JimsHH.LegacyCRMID'
    final = json.dumps({'agent': 'TRANSFORMATION_AGENT', 'result': {'rules': [
        {'target_attribute': 'LEGACY_ID__C', 'rule': rule, 'description': 'Prefix unchanged ID'}]},
        'message': 'Generated rule', 'status': 'completed', 'artifact_type': 'transformation_rules'})
    calls = []
    def run(messages, **kwargs):
        calls.append(messages)
        budget_messages(messages, max_chars=60000, max_bytes=65536)
        return final, 'continued', {}
    service._agent = SimpleNamespace(run_detailed=run)
    service._resolved_agent_name = lambda req: 'existing-transform-agent'
    text, thread, payload = service._continue_context_retrieval(request, json.dumps({'meta': {'delegation': delegation}}), {}, None)
    response = service._build_chat_response(request, raw_text=text, raw_payload=payload,
                                           thread_id=thread, parent_message_id=None, semantic_refresh=None)
    assert response.result.rules[0].rule == rule
    assert len(calls) == 1
    complex_request = request.model_copy(update={'meta': {'auto_map_stage': 'complex_transformation'}})
    assert not service._uses_exact_context_retrieval(complex_request)


def test_wide_schema_followup_fits_wire_budget_and_retains_exact_evidence():
    import json
    from copy import deepcopy
    from app.core.assistant_context import project_assistant_context

    columns = [{'name': f'COLUMN_{index}', 'data_type': 'VARCHAR',
                'description': 'Source business metadata ' * 10} for index in range(591)]
    rows = [{'id': str(index), 'target_column': f'TARGET_{index}',
             'expression': f'TRIM(source.COLUMN_{index})',
             'alternatives': [{'reason': 'Preserve exact evidence ' * 30}]} for index in range(37)]
    prior_answer = '**Source:** `ACCOUNTS.NAME_R` maps to `HOUSEHOLD.NAME`.'
    source = {'data': {'intent': 'CHAT', 'message': 'Can you give same response but properly highlight column names'},
              'context': {'project_id': '401', 'sttm_id': '1001',
                'selected_columns_by_table': {'DB.SOURCE.ACCOUNTS': [column['name'] for column in columns]},
                'relation_graph': {'nodes': [{'relation_id': 'source', 'alias': 'source', 'output_columns': columns}],
                                   'edges': [{'join_type': 'LEFT', 'conditions': [{'left_column': 'ID', 'right_column': 'ID'}]}],
                                   'value_bindings': [{'binding_id': 'prefix', 'value': 'FPT_DYN_'}]},
                'learning_context': {'correction_history': [{'prevention_hint': 'Never use next review as last review'}]},
                'workspace_context': {'checked_mapping_row_ids': ['0'], 'mapping_rows': rows,
                                      'filters': {'filter_sql': 'ACTIVE = TRUE'},
                                      'conversation_history': [{'role': 'assistant', 'content': prior_answer}]}}}
    original = deepcopy(source)
    packet, store = scoped_context(project_assistant_context(source))
    wire = [{'role': 'user', 'content': [{'type': 'text', 'text': json.dumps(packet)}]}]
    budget_messages(wire, max_chars=60000, max_bytes=65536)
    assert len(json.dumps(wire).encode()) < 45000  # Leave room for exact retrieval.
    assert packet['context']['workspace_context']['mapping_rows'] == [rows[0]]
    assert packet['context']['relation_graph']['edges'] == original['context']['relation_graph']['edges']
    assert packet['context']['relation_graph']['value_bindings'] == original['context']['relation_graph']['value_bindings']
    assert packet['context']['learning_context']['correction_history'] == original['context']['learning_context']['correction_history']
    assert packet['context']['recent_visible_answer']['content'] == prior_answer
    presentation = packet['context']['response_presentation']
    assert 'inline backticks' in presentation['identifiers']
    assert '**bold**' in presentation['emphasis']
    assert 'without inventing facts' in presentation['followups']
    for key, expected in [('workspace.mapping_rows', rows), ('relation_columns:source', columns)]:
        result = retrieve_context(store, {'snapshot_hash': store['snapshot_hash'], 'section': key,
            'section_hash': store['manifest'][key]['sha256'], 'start': 1, 'end': 2}, 16384)
        assert result['data'] == expected[1:2]
    active_source = deepcopy(source)
    active_source['context']['workspace_context']['checked_mapping_row_ids'] = []
    active_source['context']['workspace_context']['active_mapping_row_id'] = '1'
    active_packet, _ = scoped_context(project_assistant_context(active_source))
    assert active_packet['context']['workspace_context']['mapping_rows'] == [rows[1]]
    # Escaping and multibyte identifiers count at the complete-message boundary.
    unicode_source = deepcopy(source)
    unicode_source['context']['workspace_context']['mapping_rows'][0]['expression'] = '"客户" || \'雪\\\\\''
    unicode_packet, unicode_store = scoped_context(project_assistant_context(unicode_source))
    assert unicode_packet['context']['workspace_context']['mapping_rows'][0]['expression'] == unicode_source['context']['workspace_context']['mapping_rows'][0]['expression']
    continuation = {**unicode_packet, 'retrieved_workspace_context': [{'data': unicode_store['sections']['relation_columns:source'][:15]}]}
    budget_messages([{'role': 'user', 'content': [{'type': 'text', 'text': json.dumps(continuation, ensure_ascii=False)}]}],
                    max_chars=60000, max_bytes=65536)
    assert source == original


def test_large_transform_dependency_metadata_is_exactly_retrievable():
    payload = {'data': {'intent': 'TRANSFORM'}, 'context': {
        'context_selection': {'unresolved_references': ['identifier' * 20000]},
        'key_contracts': [{'sql': 'exact key constraint ' * 10000}],
        'relation_graph': {'value_bindings': [{'binding_id': 'prefix', 'value': 'FPT_DYN_'}]},
    }}
    packet, store = scoped_context(payload)
    assert store['sections']['context.context_selection'] == payload['context']['context_selection']
    assert store['sections']['context.key_contracts'] == payload['context']['key_contracts']
    assert packet['context']['relation_graph'] == payload['context']['relation_graph']