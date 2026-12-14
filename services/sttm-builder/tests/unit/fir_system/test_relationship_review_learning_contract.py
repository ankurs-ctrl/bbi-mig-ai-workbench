from pathlib import Path


ROOT = Path(__file__).resolve().parents[5]
PROCEDURES = ROOT / "infra" / "snowflake" / "fir_system" / "procedures"


def test_relationship_review_events_are_first_class_fir_learning_inputs() -> None:
    collect = (PROCEDURES / "sp-fir-collect-feedback.sql").read_text()
    inferences = (PROCEDURES / "sp-fir-generate-inferences.sql").read_text()
    recommendations = (PROCEDURES / "sp-fir-generate-recommendations.sql").read_text()
    curation = (PROCEDURES / "sp-fir-create-semantic-version.sql").read_text()

    assert "semantic_relationship.accepted" in collect
    assert "semantic_relationship.used" in collect
    assert "relationship_pattern" in inferences
    assert "relationship_pattern" in recommendations
    assert "outcome not in ('accepted', 'used')" in curation
