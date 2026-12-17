from app.agent_runs.models import AgentRunEvent
from app.agent_runs.prior_evidence import _prior_run_evidence


def test_followup_uses_event_data_evidence_references_not_nonexistent_attribute():
    event=AgentRunEvent(event_id='event-one',run_id='run-one',sequence=1,event_type='tool.completed',
        status='succeeded',safe_summary='Verified source contract',
        data={'label':'Verify table contract','result_preview':{'table':'DB.SC.LOAN'},'evidence_refs':['contract-one']})
    result=_prior_run_evidence([event])
    assert result[0]['evidence_refs']==['contract-one']
    assert result[-1]['event_type']=='verified.catalog_scope'
    assert result[-1]['result_preview']['candidates']==['DB.SC.LOAN']


def test_failed_tool_preview_is_not_promoted_to_verified_catalog_scope():
    event=AgentRunEvent(event_id='event-two',run_id='run-one',sequence=2,event_type='tool.completed',
        status='failed',safe_summary='Inspection failed',data={'result_preview':{'table':'DB.SC.UNKNOWN'}})
    assert not any(e['event_type']=='verified.catalog_scope' for e in _prior_run_evidence([event]))
