from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import pytest
import yaml
from scripts import bootstrap_sttm_metadata_infra as bootstrap


def original_spec():
    return {'models':{'orchestration':'client-model'}, 'orchestration':{'budget':{'seconds':300,'tokens':16000}},
        'instructions':{'orchestration':'old instructions','response':'old format'},
        'tools':[{'tool_spec':{'name':'ExistingTool','type':'generic'}}],
        'tool_resources':{'ExistingTool':{'identifier':'CLIENT.META.EXISTING'}},
        'custom_client_setting':{'preserve':True}}


def connection(monkeypatch, original, default='LIVE'):
    state={'spec':deepcopy(original),'sql':[]}
    class Cursor:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def execute(self,sql):
            state['sql'].append(sql)
            assert sql.startswith('ALTER AGENT CLIENT.META.')
            state['spec']=json.loads(sql.split('$$')[1])
    conn=SimpleNamespace(cursor=Cursor)
    monkeypatch.setattr(bootstrap,'_fetch_single_row_dict',lambda *args:{
        'agent_spec':json.dumps(state['spec']),'default_version_name':default})
    return conn,state


@pytest.mark.parametrize('name,file',[
    ('AGT_SOURCE_MAPPING','agent_spec_source_mapping.yaml'),
    ('AGT_TRANSFORMATION_RULE','agent_spec_transformation_rule.yaml'),
    ('AGT_STTM_BUILDER','agent_spec_sttm_builder.yaml')])
def test_existing_agent_instructions_update_without_losing_runtime_tools_or_identity(monkeypatch,name,file):
    old=original_spec();conn,state=connection(monkeypatch,old)
    template=yaml.safe_load((bootstrap.ROOT_DIR/'infra/snowflake/agents'/file).read_text())
    result=bootstrap.synchronize_mapping_agent(conn,'CLIENT.META','EXISTING_WH',name,template)
    actual=state['spec']
    for key in set(old)-{'instructions','tools','tool_resources'}:
        assert actual[key]==old[key]
    assert actual['instructions']==template['instructions']
    assert actual['tools'][0]==old['tools'][0]
    assert actual['tool_resources']['ExistingTool']==old['tool_resources']['ExistingTool']
    assert result['runtime_preserved'] and result['updated']
    assert len(state['sql'])==1 and 'CREATE OR REPLACE' not in state['sql'][0]
    again=bootstrap.synchronize_mapping_agent(conn,'CLIENT.META','EXISTING_WH',name,template)
    assert not again['updated'] and len(state['sql'])==1


def test_named_default_requires_existing_version_promotion_without_altering_live(monkeypatch):
    conn,state=connection(monkeypatch,original_spec(),default='V2_PRODUCTION')
    with pytest.raises(RuntimeError,match='named default'):
        bootstrap.synchronize_mapping_agent(conn,'CLIENT.META','WH','AGT_STTM_BUILDER',{'instructions':{}})
    assert not state['sql']


def test_failed_default_verification_stops_deployment(monkeypatch):
    conn,state=connection(monkeypatch,original_spec())
    monkeypatch.setattr(bootstrap,'_fetch_single_row_dict',lambda *args:{'agent_spec':json.dumps(original_spec())})
    with pytest.raises(RuntimeError,match='verification failed'):
        bootstrap.synchronize_mapping_agent(conn,'CLIENT.META','WH','AGT_STTM_BUILDER',{'instructions':{'response':'new'}})


def test_tool_repair_alters_existing_agent_instead_of_replacing_grants():
    sql=[]
    class Cursor:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def execute(self,text):sql.append(text)
    bootstrap._replace_agent(SimpleNamespace(cursor=Cursor),agent_name='CLIENT.META.AGT_STTM_BUILDER',profile='existing',spec=original_spec())
    assert sql[0].startswith('ALTER AGENT ')
    assert 'CREATE OR REPLACE' not in sql[0]


def test_last_default_commits_new_contract_and_preserves_previous_version(monkeypatch):
    old=original_spec();conn,state=connection(monkeypatch,old,default='LAST')
    events=[]
    class Cursor:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def execute(self,sql):
            events.append(sql)
            if 'SET SPECIFICATION' in sql: state['spec']=json.loads(sql.split('$$')[1])
    conn.cursor=Cursor
    def versions(*args):
        return [{'is_default':'true','name':'VERSION$2' if any(' COMMIT ' in e for e in events) else 'VERSION$1',
            'agent_spec':state['spec'] if any(' COMMIT ' in e for e in events) else old},
            *([] if any(' COMMIT ' in e for e in events) else [{'spec_file_path':'agent/versions/live/','agent_spec':state['spec']}])]
    monkeypatch.setattr(bootstrap,'_agent_version_rows',versions)
    result=bootstrap.synchronize_mapping_agent(conn,'CLIENT.META','WH','AGT_STTM_BUILDER',{'instructions':{'response':'new'}})
    assert result['updated'] and len(events)==2
    assert 'MODIFY LIVE VERSION' in events[0] and ' COMMIT ' in events[1]
    assert not any('DROP' in e or 'SET DEFAULT_VERSION' in e for e in events)


def test_unpublished_live_changes_are_not_overwritten(monkeypatch):
    old=original_spec();conn,state=connection(monkeypatch,old,default='LAST')
    changed=deepcopy(old);changed['instructions']['response']='Team work in progress'
    monkeypatch.setattr(bootstrap,'_agent_version_rows',lambda *args:[
        {'is_default':'true','agent_spec':old},
        {'spec_file_path':'agent/versions/live/','agent_spec':changed}])
    with pytest.raises(RuntimeError,match='unpublished LIVE'):
        bootstrap.synchronize_mapping_agent(conn,'CLIENT.META','WH','AGT_STTM_BUILDER',{'instructions':{'response':'new'}})
    assert not state['sql']
