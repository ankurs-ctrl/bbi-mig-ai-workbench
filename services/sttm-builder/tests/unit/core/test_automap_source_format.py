"""Conflicting or malformed model references stay isolated to their target."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from app.core.automap_batch import invoke_batch
from app.core.automap_source_format import normalize_source_objects
from tests.unit.core.test_automap_fast_batch import FinalAgent, prepared_request, service
from tests.unit.core.test_automap_fast_context import fast_payload, plan_for, unpack


def source(column="X47", **changes):
    return {"source_column": column, "source_table": "D.S.A", "sql_qualifier": "a", **changes}


def mapping(attributes):
    return {"source_attributes": attributes, "confidence_score": .9,
            "transformation_classification": "direct"}


def envelope(rows):
    return {"agent": "AGT_SOURCE_MAPPING", "data": {"result": {"mappings": rows}}}


@pytest.mark.parametrize("column", ['b.X47', 'a.X47', 'D.S.A.X47', '"b"."X47"'])
def test_object_requires_unqualified_column_without_silently_dropping_qualifier(column):
    _, plan = plan_for()
    original = envelope({"NAME0": mapping([source(column)])})
    result = normalize_source_objects(original, plan)
    assert result == original
    assert isinstance(result["data"]["result"]["mappings"]["NAME0"]["source_attributes"][0], dict)


@pytest.mark.parametrize("field", ["source_column", "source_table", "sql_qualifier"])
@pytest.mark.parametrize("invalid", ["(", '"unterminated'])
@pytest.mark.parametrize("bad_first", [True, False])
def test_parse_error_keeps_valid_sibling_and_original_envelope(field, invalid, bad_first):
    _, plan = plan_for(fast_payload(2))
    rows = {"NAME0": mapping([source()]), "NAME1": mapping([source(**{field: invalid})])}
    if bad_first:
        rows = dict(reversed(list(rows.items())))
    original = envelope(rows)
    before = deepcopy(original)
    result = normalize_source_objects(original, plan)["data"]["result"]["mappings"]
    assert result["NAME0"]["source_attributes"] == ['a."X47"']
    assert isinstance(result["NAME1"]["source_attributes"][0], dict)
    assert original == before


@pytest.mark.parametrize("field", ["source_attributes", "candidate_source_attributes"])
def test_malformed_candidate_or_selected_object_is_not_silently_dropped(field):
    _, plan = plan_for(fast_payload(2))
    bad = mapping([source()])
    bad[field] = [source("(")]
    result = normalize_source_objects(envelope({"NAME0": mapping([source()]), "NAME1": bad}), plan)
    rows = result["data"]["result"]["mappings"]
    assert rows["NAME0"]["source_attributes"] == ['a."X47"']
    assert isinstance(rows["NAME1"][field][0], dict)


@pytest.mark.parametrize("bad_source", [source("b.X47"), source("("), source(sql_qualifier="("),
                                       source(source_table='"unterminated')])
@pytest.mark.parametrize("repair_succeeds", [True, False])
def test_worker_repairs_only_bad_target_and_preserves_grounded_sibling(bad_source, repair_succeeds):
    first = envelope({"NAME0": mapping([source()]), "NAME1": mapping([bad_source])})
    second = envelope({"NAME1": mapping(["a.X47"] if repair_succeeds else [bad_source])})
    builder = service(FinalAgent([json.dumps(first), json.dumps(second)]))
    raw, _, _ = invoke_batch(builder, prepared_request(fast_payload(2)), SimpleNamespace())
    rows = json.loads(raw)["data"]["result"]["mappings"]
    assert rows["NAME0"]["source_attributes"] == ['a."X47"']
    assert len(builder._agent.calls) == 2
    repair = unpack(builder._agent.calls[1][0])
    assert [item["target_attribute"] for item in repair["data"]["attributes"]] == ["NAME1"]
    if repair_succeeds:
        assert rows["NAME1"]["source_attributes"] == ["a.X47"]
    else:
        assert rows["NAME1"]["source_attributes"] == []
        assert rows["NAME1"]["transformation_classification"] == "unresolved"


@pytest.mark.parametrize("column", ["X47", "x47", '"X47"'])
def test_valid_unqualified_identifiers_still_normalize(column):
    _, plan = plan_for()
    result = normalize_source_objects(envelope({"NAME0": mapping([source(column)])}), plan)
    assert result["data"]["result"]["mappings"]["NAME0"]["source_attributes"] == ['a."X47"']


def test_dot_inside_quoted_column_is_not_mistaken_for_qualifier():
    plan = SimpleNamespace(prepared=SimpleNamespace(records=[SimpleNamespace(
        kind="source_column", record_id="one", body={"eligible": True, "name": "X.47", "column": '"X.47"',
            "binding": {"relation_id": "a", "sql_qualifier": "a"}})]),
        record_group={"one": "group"}, selected={"group"}, store=SimpleNamespace(nodes={}))
    plan.admitted_sources = lambda: plan.prepared.records
    result = normalize_source_objects(envelope({"NAME0": mapping([
        {"source_column": '"X.47"', "sql_qualifier": "a"}])}), plan)
    assert result["data"]["result"]["mappings"]["NAME0"]["source_attributes"] == ['a."X.47"']


def test_generated_unquoted_citation_resolves_selected_dependencies_and_intent():
    from app.core.automap_citations import source_record_id
    _, plan = plan_for(fast_payload())
    row = mapping([source_record_id('a."X47"')])
    row['source_dependencies'] = ['src:a.X47']
    row['rule_intent'] = {'description':'Trim current field', 'required_columns':['src:a.X47']}
    before = deepcopy(row)
    result = normalize_source_objects(envelope({'NAME0':row}), plan)['data']['result']['mappings']['NAME0']
    assert result['source_attributes'] == ['a."X47"']
    assert result['source_dependencies'] == ['a."X47"']
    assert result['rule_intent']['required_columns'] == ['a."X47"']
    assert row == before


def test_unknown_citation_is_not_blindly_stripped():
    _, plan = plan_for(fast_payload())
    row = mapping(['src:unknown.X47'])
    result = normalize_source_objects(envelope({'NAME0':row}), plan)['data']['result']['mappings']['NAME0']
    assert result['source_attributes'] == ['src:unknown.X47']


@pytest.mark.parametrize('target,columns',[
    ('WAA_CONSENT__C',['FP_CONSENTAPPROACH_FORMATTEDVALUE']),
    ('BILLINGSTREET',['ADDRESS1_LINE1','ADDRESS1_LINE2','ADDRESS1_LINE3']),
])
def test_incident_citation_spelling_reaches_transformation_packet(target,columns):
    from types import SimpleNamespace
    from app.core.automap_transform import transformation_packet
    alias='accounts_80ydxi'
    source_table={'database':'D','schema':'S','table':'ACCOUNTS'}
    target_table={'database':'D','schema':'T','table':'CONTACT'}
    records=[SimpleNamespace(record_id='column:'+column,body={'column':'"'+column+'"','name':column,
        'binding':{'sql_qualifier':alias,'relation_id':'acct'}}) for column in columns]
    plan=SimpleNamespace(admitted_sources=lambda:records,store=SimpleNamespace(original={},nodes={'acct':{'table':source_table}}))
    raw=mapping(['src:'+alias+'.'+column for column in columns])
    raw['source_dependencies']=list(raw['source_attributes'])
    raw['rule_intent']={'description':'Use the current supplied contract','required_columns':list(raw['source_attributes'])}
    selected=normalize_source_objects(envelope({target:raw}),plan)['data']['result']['mappings'][target]
    expected=[alias+'."'+column+'"' for column in columns]
    assert selected['source_attributes']==selected['source_dependencies']==selected['rule_intent']['required_columns']==expected
    payload={'context':{'source_tables':[source_table],'target_table':target_table,
        'semantic_context':[{'table':source_table,'semantic_model':{'attributes':[{'name':column,'data_type':'VARCHAR'} for column in columns]}}],
        'relation_graph':{'nodes':[{'relation_id':'acct','alias':alias,'kind':'PHYSICAL_TABLE','table':source_table,
            'output_columns':[{'name':column,'data_type':'VARCHAR'} for column in columns]}],'edges':[]}},
        'data':{'attributes':[{'target_attribute':target,'target_table':target_table,'selected_mapping':selected}]}}
    packet=transformation_packet(payload,factor=False)
    assert packet['data']['attributes'][0]['selected_mapping']['source_dependencies']==expected


@pytest.mark.parametrize('label', ['constant', 'literal'])
def test_literal_category_alias_preserves_explicit_sql_null(label):
    _, plan = plan_for()
    original = envelope({'NAME0': {'source_attributes': [], 'mapping_mode': 'constant',
        'constant_value': 'NULL', 'preprocessing_rule_type': 'Value',
        'transformation_classification': label, 'confidence_score': .8}})
    result = normalize_source_objects(original, plan)['data']['result']['mappings']['NAME0']
    assert result['transformation_classification'] == 'value'
    assert result['constant_value'] == 'NULL'
    assert result['mapping_mode'] == 'constant'


@pytest.mark.parametrize('label', ['derived', 'custom', 'transformation'])
def test_custom_category_alias_requires_actual_content_and_still_routes_to_specialist(label):
    _, plan = plan_for()
    row = {**mapping(['a.X47']), 'transformation_classification':label,
           'preprocessing_rule':'TRIM(a.X47)'}
    result = normalize_source_objects(envelope({'NAME0':row}), plan)['data']['result']['mappings']['NAME0']
    assert result['transformation_classification'] == 'complex'
    assert result['preprocessing_rule'] == 'TRIM(a.X47)'
    row.pop('preprocessing_rule')
    result = normalize_source_objects(envelope({'NAME0':row}), plan)['data']['result']['mappings']['NAME0']
    assert result['transformation_classification'] == label


def test_client_physical_table_citation_resolves_sources_dependencies_and_declared_expression():
    alias = 'accounts_80ydxi'
    table = {'database':'D','schema':'S','table':'ACCOUNTS'}
    records = [SimpleNamespace(record_id='column:country',body={'column':'"ADDRESS1_COUNTRY"',
        'name':'ADDRESS1_COUNTRY','binding':{'sql_qualifier':alias,'relation_id':'acct'}})]
    plan = SimpleNamespace(admitted_sources=lambda:records,
        store=SimpleNamespace(original={},nodes={'acct':{'table':table}}))
    citation = 'src:ACCOUNTS.ADDRESS1_COUNTRY'
    row = mapping([citation])
    row.update(source_dependencies=[citation],rule_intent={'required_columns':[citation]},
        preprocessing_rule=f"COALESCE({citation}, 'literal {citation}') /* {citation} */")
    resolved = normalize_source_objects(envelope({'NAME0':row}),plan)['data']['result']['mappings']['NAME0']
    expected = alias+'."ADDRESS1_COUNTRY"'
    assert resolved['source_attributes'] == resolved['source_dependencies'] == [expected]
    assert resolved['rule_intent']['required_columns'] == [expected]
    assert resolved['preprocessing_rule'] == f"COALESCE({expected}, 'literal {citation}') /* {citation} */"
    records.append(SimpleNamespace(record_id='column:other-country',body={'column':'"ADDRESS1_COUNTRY"',
        'name':'ADDRESS1_COUNTRY','binding':{'sql_qualifier':'other_accounts','relation_id':'other'}}))
    plan.store.nodes['other'] = {'table':table}
    ambiguous = normalize_source_objects(envelope({'NAME0':row}),plan)['data']['result']['mappings']['NAME0']
    assert ambiguous['source_attributes'] == [citation]
    assert ambiguous['preprocessing_rule'] == row['preprocessing_rule']


def test_deferred_authorized_citation_normalizes_without_bypassing_admission():
    from app.core.automap_admission_context import CandidateAdmissionError
    from app.schema.sttm_builder import AttributeMapping
    _, plan = plan_for(fast_payload())
    admitted = plan.admitted_sources()
    record = admitted[0]
    plan.admitted_sources = lambda: [card for card in admitted if card.record_id != record.record_id]
    ref = f'{record.body["binding"]["sql_qualifier"]}.{record.body["column"]}'
    from app.core.automap_fast_context import _reference_key
    plan.allowed.remove(_reference_key(ref))
    result = normalize_source_objects(envelope({'NAME0': mapping(['src:' + ref])}), plan)
    row = result['data']['result']['mappings']['NAME0']
    assert row['source_attributes'] == [ref]
    with pytest.raises(CandidateAdmissionError) as caught:
        plan.validate_candidate(AttributeMapping.model_validate(row))
    assert caught.value.code == 'unadmitted_binding'
