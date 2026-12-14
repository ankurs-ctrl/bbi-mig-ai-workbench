import pytest

from app.routers.upload import (
    _bind_upload_explanations,
    _build_variable_approval,
    _parse_llm_json,
    _valid_upload_explanations,
)


def test_parse_upload_explanation_from_chat_completion_envelope() -> None:
    payload = {
        "choices": [
            {
                "messages": [
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    '```json\n{"overview":"Household lineage",'
                                    '"relationships":[],"ctes":[]}\n```'
                                ),
                            }
                        ]
                    }
                ]
            }
        ]
    }

    parsed = _parse_llm_json(payload)

    assert parsed["overview"] == "Household lineage"
    assert parsed["relationships"] == []


def test_parse_upload_explanation_from_json_string() -> None:
    parsed = _parse_llm_json(
        '{"overview":"Mapped SQL","relationships":[],"ctes":[]}'
    )

    assert parsed["overview"] == "Mapped SQL"


def test_variable_approval_accepts_only_project_value_candidates() -> None:
    attributes = {
        "variable_bindings": [
            {"name": "FirmId", "project_value_candidate": True},
            {"name": "SourceDb", "project_value_candidate": False},
            {"name": "RunDate", "project_value_candidate": True},
        ]
    }

    approval = _build_variable_approval(attributes, ["firmid"])

    assert approval["approved_names"] == ["FirmId"]
    assert approval["rejected_names"] == ["RunDate"]
    with pytest.raises(ValueError, match="SourceDb"):
        _build_variable_approval(attributes, ["SourceDb"])


def test_upload_explanation_contract_rejects_partial_model_output() -> None:
    assert _valid_upload_explanations(
        {"overview": "Mapped SQL", "relationships": [], "ctes": []}
    )
    assert not _valid_upload_explanations({"overview": "Missing arrays"})
    assert not _valid_upload_explanations(
        {"overview": "Wrong item", "relationships": ["join"], "ctes": []}
    )


def test_explanation_binding_uses_evidence_id_not_array_order():
    evidence = {"joins": [{"evidence_id": "join:0"}, {"evidence_id": "join:1"}], "ctes": []}
    response = {"overview": "SQL", "ctes": [], "relationships": [
        {"evidence_id": "join:1", "title": "second", "explanation": "Second join", "risk": "Unknown uniqueness"},
        {"evidence_id": "join:0", "title": "first", "explanation": "First join", "risk": "Unknown uniqueness"},
    ]}
    result = _bind_upload_explanations(response, evidence)
    assert [item["title"] for item in result["relationships"]] == ["first", "second"]
    response["relationships"].pop()
    with pytest.raises(ValueError, match="evidence IDs"):
        _bind_upload_explanations(response, evidence)


def test_cte_name_is_bound_from_evidence_not_generated():
    response = {"overview": "SQL", "relationships": [], "ctes": [
        {"evidence_id": "cte:0", "name": "invented", "summary": "Filters rows", "classification_explanation": "Reusable"},
    ]}
    result = _bind_upload_explanations(response, {"joins": [], "ctes": [{"evidence_id": "cte:0", "name": "actual"}]})
    assert result["ctes"][0]["name"] == "actual"
