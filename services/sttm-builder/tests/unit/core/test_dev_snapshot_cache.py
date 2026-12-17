from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dev_snapshot_cache import DevSnapshotCacheMiddleware


def test_auto_mode_records_then_replays_read_response(tmp_path):
    app = FastAPI()
    calls = {"count": 0}

    @app.post("/api/v1/table-selection/databases")
    def databases():
        calls["count"] += 1
        return {"data": [{"database_name": "FOCUS_DB_2"}], "call": calls["count"]}

    app.add_middleware(
        DevSnapshotCacheMiddleware,
        mode="auto",
        directory=str(tmp_path),
        ttl_seconds=3600,
    )
    client = TestClient(app)
    first = client.post(
        "/api/v1/table-selection/databases",
        json={"request_id": "one", "data": {}},
    )
    second = client.post(
        "/api/v1/table-selection/databases",
        json={"request_id": "two", "data": {}},
    )

    assert first.json()["call"] == 1
    assert second.json()["call"] == 1
    assert second.headers["x-workbench-dev-snapshot"] == "hit"
    assert calls["count"] == 1


def test_mutating_or_preview_routes_are_never_cached(tmp_path):
    app = FastAPI()
    calls = {"count": 0}

    @app.post("/api/v1/mapping-sql/preview")
    def preview():
        calls["count"] += 1
        return {"call": calls["count"]}

    app.add_middleware(
        DevSnapshotCacheMiddleware,
        mode="auto",
        directory=str(tmp_path),
        ttl_seconds=3600,
    )
    client = TestClient(app)
    assert client.post("/api/v1/mapping-sql/preview").json()["call"] == 1
    assert client.post("/api/v1/mapping-sql/preview").json()["call"] == 2
    assert not list(tmp_path.glob("*.json"))


def test_replay_mode_returns_clear_miss_without_calling_backend(tmp_path):
    app = FastAPI()

    @app.get("/api/v1/projects")
    def projects():
        raise AssertionError("backend must not run in replay mode on a cache miss")

    app.add_middleware(
        DevSnapshotCacheMiddleware,
        mode="replay",
        directory=str(tmp_path),
        ttl_seconds=3600,
    )
    response = TestClient(app).get("/api/v1/projects")
    assert response.status_code == 503
    assert response.headers["x-workbench-dev-snapshot"] == "miss"


def test_fresh_workspace_reads_never_replay_or_record_old_pointer(tmp_path):
    app = FastAPI()
    calls = {"count": 0}

    @app.get("/api/v1/sttms/9601")
    def detail():
        calls["count"] += 1
        return {"snapshot_id": str(calls["count"])}

    app.add_middleware(DevSnapshotCacheMiddleware, mode="auto", directory=str(tmp_path), ttl_seconds=3600)
    client = TestClient(app)
    assert client.get("/api/v1/sttms/9601").json()["snapshot_id"] == "1"
    assert client.get("/api/v1/sttms/9601").headers["x-workbench-dev-snapshot"] == "hit"
    for expected in ("2", "3"):
        response = client.get("/api/v1/sttms/9601?force_refresh=true")
        assert response.json()["snapshot_id"] == expected
        assert "x-workbench-dev-snapshot" not in response.headers
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_successful_mapping_save_drops_cached_project_reads(tmp_path):
    app = FastAPI()
    calls = {"summary": 0, "databases": 0}

    @app.get("/api/v1/projects/summary")
    def summary():
        calls["summary"] += 1
        return {"call": calls["summary"]}

    @app.post("/api/v1/table-selection/databases")
    def databases():
        calls["databases"] += 1
        return {"call": calls["databases"]}

    @app.post("/api/v1/sttms/42/autosave")
    def autosave():
        return {"ok": True}

    @app.post("/api/v1/sttms/43/autosave")
    def failed_autosave():
        from fastapi import HTTPException
        raise HTTPException(status_code=500, detail="boom")

    app.add_middleware(DevSnapshotCacheMiddleware, mode="auto", directory=str(tmp_path), ttl_seconds=3600)
    client = TestClient(app)
    client.get("/api/v1/projects/summary")
    client.post("/api/v1/table-selection/databases", json={})
    assert client.get("/api/v1/projects/summary").headers["x-workbench-dev-snapshot"] == "hit"

    client.post("/api/v1/sttms/43/autosave")
    assert client.get("/api/v1/projects/summary").headers["x-workbench-dev-snapshot"] == "hit"

    client.post("/api/v1/sttms/42/autosave")
    fresh = client.get("/api/v1/projects/summary")
    assert fresh.json()["call"] == 2
    assert "x-workbench-dev-snapshot" not in fresh.headers
    # Unrelated metadata reads stay cached.
    assert client.post("/api/v1/table-selection/databases", json={}).headers["x-workbench-dev-snapshot"] == "hit"


def test_replay_only_fresh_read_fails_explicitly_without_network(tmp_path):
    app = FastAPI()

    @app.get("/api/v1/sttms/9601")
    def detail():
        raise AssertionError("Replay-only refresh must remain offline")

    app.add_middleware(DevSnapshotCacheMiddleware, mode="replay", directory=str(tmp_path), ttl_seconds=3600)
    response = TestClient(app).get("/api/v1/sttms/9601?force_refresh=true")
    assert response.status_code == 503
    assert "replay-only" in response.json()["detail"]
