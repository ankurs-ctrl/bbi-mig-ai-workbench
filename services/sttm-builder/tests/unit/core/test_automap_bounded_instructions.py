import json
from pathlib import Path

import yaml

from app.core.automap_tools import normalize_delegation

ROOT = Path(__file__).resolve().parents[5]


def test_source_v3_protocol_has_bounded_evidence_requests_and_backend_modes():
    spec = yaml.safe_load((ROOT / "infra/snowflake/agents/agent_spec_source_mapping.yaml").read_text())
    text = spec["instructions"]["orchestration"]
    assert 'meta.evidence_requests' in text and 'up to 10 exact indexed source refs' in text
    assert 'source | attribute | constant' in text
    assert 'precedent_decision followed | adapted | rejected' in text
    assert 'decision_basis.citations' in text and 'val:$NAME' in text
    assert 'meta.delegation=' not in text
    assert spec["models"]["orchestration"] == "claude-haiku-4-5"
    assert spec["orchestration"]["budget"] == {"seconds": 300, "tokens": 16000}


def test_specialist_and_fir_specs_preserve_execution_authority():
    for file, phrases in {
        "agent_spec_transformation_rule.yaml": ["backend-owned batched specialist", "admitted_source_attributes", "exact_record_dictionary"],
        "agent_spec_fir_system.yaml": ["non-authoritative", "preserve original", "FIR_CANONICAL_HISTORY_V1"],
    }.items():
        text = yaml.safe_load((ROOT / "infra/snowflake/agents" / file).read_text(encoding="utf-8"))["instructions"]["orchestration"]
        for phrase in phrases:
            assert phrase.lower() in text.lower()