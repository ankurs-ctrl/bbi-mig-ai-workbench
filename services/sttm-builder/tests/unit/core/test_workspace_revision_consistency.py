from types import SimpleNamespace

from app.core.conversation_memory import ConversationMemoryService
from app.core.project_service import ProjectService


class _InsertQuery:
    def __init__(self, recorder, query, params):
        self._recorder = recorder
        self._query = query
        self._params = params

    def collect(self):
        self._recorder.append((self._query, self._params))
        return []


class _InsertSession:
    def __init__(self):
        self.calls = []

    def sql(self, query, params=None):
        return _InsertQuery(self.calls, query, params)


def test_snapshot_payload_contains_generated_immutable_id_before_insert() -> None:
    service = ConversationMemoryService.__new__(ConversationMemoryService)
    service._session = _InsertSession()
    service._settings = SimpleNamespace(
        snowflake_workspace_snapshots_table="DB.SCHEMA.TBL_WORKSPACE_SNAPSHOTS",
        qualify_metadata_object_name=lambda value: value,
    )
    service.ensure_storage_exists = lambda: None
    snapshot = {"mapping_rows": []}

    snapshot_id = service.save_workspace_snapshot(
        session_id="session",
        thread_id="thread",
        context_hash="hash",
        snapshot_payload=snapshot,
        sttm_id="100",
    )

    assert snapshot["snapshot_id"] == snapshot_id
    inserted_json = service._session.calls[0][1][15]
    assert f'"snapshot_id": "{snapshot_id}"' in inserted_json


class _SnapshotRow:
    def __init__(self, payload):
        self._payload = payload

    def as_dict(self):
        return self._payload


class _SnapshotSession:
    def __init__(self):
        self.query = ""

    def sql(self, query):
        self.query = query
        return SimpleNamespace(
            collect=lambda: [_SnapshotRow({
                "SNAPSHOT_ID": "snapshot_current",
                "SNAPSHOT_PAYLOAD": {"snapshot_id": "snapshot_old"},
                "RAW_MAPPING_SQL": "",
                "PARSED_MAPPING_MODEL": {},
            })],
        )


def test_latest_snapshot_uses_pointer_and_overwrites_payload_identity() -> None:
    service = ProjectService.__new__(ProjectService)
    service._session = _SnapshotSession()
    service._settings = SimpleNamespace(
        snowflake_workspace_snapshots_table="DB.SCHEMA.TBL_WORKSPACE_SNAPSHOTS",
        qualify_metadata_object_name=lambda value: value,
    )

    snapshot = service._latest_snapshot("sttm_1", snapshot_id="snapshot_current")

    assert "AND SNAPSHOT_ID = 'snapshot_current'" in service._session.query
    assert snapshot["snapshot_id"] == "snapshot_current"


def test_dependency_only_ctes_remain_durable_but_not_outer_selected():
    from app.schema.workspace_context import WorkbenchContextSnapshotV2
    snapshot = WorkbenchContextSnapshotV2.model_validate({
        "page": "builder", "surface": "SOURCE_SELECTION", "action": "import.completed",
        "derived_sources": [
            {"id": "base", "sql_text": "SELECT ID FROM DB.S.T", "is_selected": False},
            {"id": "final", "sql_text": "WITH base AS (SELECT ID FROM DB.S.T) SELECT ID FROM base",
             "is_selected": True, "parent_derived_source_ids": ["base"]},
        ],
    })
    assert snapshot.selected_derived_source_ids() == ["final"]
    assert [item["id"] for item in snapshot.model_dump()["derived_sources"]] == ["base", "final"]
    restored = WorkbenchContextSnapshotV2.model_validate(snapshot.model_dump())
    assert restored.selected_derived_source_ids() == ["final"]