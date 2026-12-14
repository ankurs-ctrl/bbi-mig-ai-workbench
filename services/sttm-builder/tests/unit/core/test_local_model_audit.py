import json

import pytest

from app.core.local_model_audit import capture


def test_local_capture_requires_opt_in_and_never_activates_in_spcs(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKBENCH_LOCAL_MODEL_AUDIT_DIR", str(tmp_path))
    monkeypatch.setenv("APP_ENV", "prod")
    assert capture("request", {"messages": []}) is None
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setenv("APP_ENV", "local")
    identifier = capture("request", {"messages": [{"text": "exact message"}]})
    result = json.loads((tmp_path / f"{identifier}.request.json").read_text())
    assert result["payload"]["messages"][0]["text"] == "exact message"
    assert len(result["sha256"]) == 64
    with pytest.raises(ValueError, match="identity"):
        capture("request", {}, correlation_id="../outside")


def test_capture_is_off_by_default(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("WORKBENCH_LOCAL_MODEL_AUDIT_DIR", raising=False)
    assert capture("request", {}) is None