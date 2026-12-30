from __future__ import annotations

from types import SimpleNamespace
import threading
import time

from app.core import prepared_context as prepared_context_module
from app.core.prepared_context import (
    PreparedWorkspaceContextService,
    invalidate_prepared_workspace_context_cache,
    merge_workspace_overlay,
)
from app.schema.prepared_context import (
    PreparedWorkspaceContextRequest,
    PreparedWorkspaceContextResponse,
)
from app.schema.workspace_context import WorkbenchContextSnapshotV1


class _Row:
    def as_dict(self) -> dict[str, str]:
        return {"FIR_EPOCH": "2026-07-26T00:00:00Z:3"}


class _Query:
    def __init__(self, session: "_Session") -> None:
        self._session = session

    def collect(self) -> list[_Row]:
        self._session.collect_count += 1
        return [_Row()]


class _Session:
    def __init__(self) -> None:
        self.collect_count = 0

    def sql(self, _statement: str) -> _Query:
        return _Query(self)


def test_semantic_selection_reuse_is_access_revision_and_force_scoped():
    from app.schema.semantic_context import SemanticContextRefreshRequest
    from pydantic import BaseModel
    class Bundle(BaseModel):
        bundle_id: str
    invalidate_prepared_workspace_context_cache()
    service = PreparedWorkspaceContextService.__new__(PreparedWorkspaceContextService)
    service._access_fingerprint = 'user1'
    service._settings = SimpleNamespace(prepared_context_l1_idle_seconds=3600)
    calls = []
    def refresh(request):
        calls.append(request)
        return Bundle(bundle_id=str(len(calls)))
    request = SemanticContextRefreshRequest(project_id='p')
    assert service._reuse_semantic_selection(request, 'v1', refresh).bundle_id == '1'
    assert service._reuse_semantic_selection(request, 'v1', refresh).bundle_id == '1'
    assert len(calls) == 1
    service._access_fingerprint = 'user2'
    service._reuse_semantic_selection(request, 'v1', refresh)
    service._reuse_semantic_selection(request, 'v2', refresh)
    service._reuse_semantic_selection(request.model_copy(update={'force': True}), 'v2', refresh)
    service._reuse_semantic_selection(request.model_copy(update={'relationships': [{'join_type': 'LEFT'}]}), 'v2', refresh)
    assert len(calls) == 5


def test_semantic_selection_invalidation_does_not_resurrect_inflight_result():
    from app.schema.semantic_context import SemanticContextRefreshRequest
    from app.core.semantic_context import invalidate_semantic_bundle_cache
    from pydantic import BaseModel
    class Bundle(BaseModel):
        bundle_id: str
    invalidate_prepared_workspace_context_cache()
    service = PreparedWorkspaceContextService.__new__(PreparedWorkspaceContextService)
    service._access_fingerprint='race'
    service._settings=SimpleNamespace(prepared_context_l1_idle_seconds=3600)
    request=SemanticContextRefreshRequest()
    calls=[]
    def refresh(request):
        calls.append(request)
        if len(calls)==1:
            invalidate_prepared_workspace_context_cache()
            invalidate_semantic_bundle_cache()
        return Bundle(bundle_id=str(len(calls)))
    assert service._reuse_semantic_selection(request,None,refresh).bundle_id=='1'
    assert service._reuse_semantic_selection(request,None,refresh).bundle_id=='2'
    invalidate_semantic_bundle_cache()
    assert service._reuse_semantic_selection(request,None,refresh).bundle_id=='3'
def test_dependency_only_cte_metadata_invalidates_prepared_context_identity():
    service = PreparedWorkspaceContextService.__new__(PreparedWorkspaceContextService)
    service._access_fingerprint = "access"
    request = PreparedWorkspaceContextRequest(workspace={"derived_sources": [
        {"id": "base", "is_selected": False, "sql_text": "SELECT ID FROM DB.S.A", "column_semantics": [{"name": "ID", "business_meaning": "Legacy contact key"}]},
        {"id": "final", "is_selected": True, "sql_text": "SELECT ID FROM base", "parent_derived_source_ids": ["base"]},
    ]})
    original = service._identity(request)
    changed = request.model_copy(deep=True)
    changed.workspace.derived_sources[0].sql_text = "SELECT ID FROM DB.S.A WHERE ACTIVE"
    assert service._identity(changed) != original
    changed = request.model_copy(deep=True)
    changed.workspace.derived_sources[0].column_semantics = [{"name": "ID", "business_meaning": "Legacy account key"}]
    assert service._identity(changed) != original


def test_fir_epoch_manifest_is_reused_until_learning_invalidation() -> None:
    invalidate_prepared_workspace_context_cache()
    session = _Session()
    service = PreparedWorkspaceContextService.__new__(PreparedWorkspaceContextService)
    service._session = session
    service._settings = SimpleNamespace(
        fir_target_mapping_patterns_v2=True,
        prepared_context_l1_idle_seconds=3600,
        snowflake_target_mapping_patterns_table="PATTERNS",
        qualify_table_name=lambda name: name,
    )
    request = PreparedWorkspaceContextRequest(workspace={})

    first = service._resolve_fir_epoch(request)
    second = service._resolve_fir_epoch(request)

    assert first.fir_epoch == "2026-07-26T00:00:00Z:3"
    assert second.fir_epoch == first.fir_epoch
    assert session.collect_count == 1

    invalidate_prepared_workspace_context_cache()
    service._resolve_fir_epoch(request)
    assert session.collect_count == 2


def test_get_returns_access_scoped_l1_handle_before_querying_l2() -> None:
    invalidate_prepared_workspace_context_cache()
    session = _Session()
    service = PreparedWorkspaceContextService.__new__(PreparedWorkspaceContextService)
    service._session = session
    service._access_fingerprint = "access"
    service._settings = SimpleNamespace(prepared_context_l1_idle_seconds=3600)
    service._table = "PREPARED_CONTEXTS"
    prepared = PreparedWorkspaceContextResponse(
        workspace_context_id="wctx_test",
        workspace_context_hash="hash",
        workspace_version="2.0",
    )
    prepared_context_module._HYDRATED_CACHE["access:wctx_test"] = (
        __import__("time").monotonic(),
        {
            "prepared": prepared.model_dump(mode="json"),
            "workspace": {},
        },
    )

    result = service.get("wctx_test")

    assert result is not None
    assert result.workspace_context_id == "wctx_test"
    assert result.cache_status == "l1"
    assert session.collect_count == 0


def test_live_workspace_overlay_wins_during_background_revalidation() -> None:
    prepared = WorkbenchContextSnapshotV1.model_validate(
        {
            "context_hash": "prepared-hash",
            "source_tables": [
                {"database": "DB", "schema": "SCH", "table": "OLD_SOURCE"},
            ],
            "target_table": {
                "database": "DB",
                "schema": "SCH",
                "table": "TARGET",
            },
            "relationships": [
                {"left": "DB.SCH.OLD_SOURCE", "right": "DB.SCH.LOOKUP"},
            ],
            "semantic": {
                "bundle_id": "sem_prepared",
                "bundle_hash": "semantic-hash",
            },
        }
    )
    live = WorkbenchContextSnapshotV1.model_validate(
        {
            "context_hash": "live-hash",
            "source_tables": [
                {"database": "DB", "schema": "SCH", "table": "NEW_SOURCE"},
            ],
            "target_table": {
                "database": "DB",
                "schema": "SCH",
                "table": "TARGET",
            },
            # An empty relation list is intentional after changing selection.
            "relationships": [],
        }
    )

    merged = merge_workspace_overlay(prepared, live)

    assert merged.context_hash == "live-hash"
    assert [table.table for table in merged.source_tables] == ["NEW_SOURCE"]
    assert merged.relationships == []
    # Prepared sections omitted by the live overlay remain available.
    assert merged.semantic.bundle_id == "sem_prepared"


_CTE_DEFINITION = ("SELECT a.ACCOUNTID AS LegacyCRMID, a.NAME AS HouseholdName "
                   "FROM D.S.ACCOUNTS AS a WHERE a.STATECODE = 'Active'")
_CURRENT_SQL = f"WITH JimsHH AS ({_CTE_DEFINITION}) SELECT * FROM JimsHH"
# Shape of the generated SQL a prepared assistant snapshot captured as authored.
_STALE_SQL = f"WITH cte_jimshh AS (WITH JimsHH AS ({_CTE_DEFINITION}) SELECT * FROM JimsHH) SELECT * FROM cte_jimshh"


def _live(**fields) -> WorkbenchContextSnapshotV1:
    return WorkbenchContextSnapshotV1.model_validate({"page": "mapping", **fields})


def test_live_mapping_sql_drops_a_different_prepared_raw_mapping_sql() -> None:
    prepared = {"mapping_sql": _STALE_SQL, "raw_mapping_sql": _STALE_SQL, "compiled_mapping_sql": _CURRENT_SQL}
    merged = merge_workspace_overlay(prepared, _live(mapping_sql=_CURRENT_SQL, compiled_mapping_sql=_CURRENT_SQL))
    assert merged.mapping_sql == _CURRENT_SQL
    assert merged.raw_mapping_sql is None


def test_prepared_raw_mapping_sql_is_kept_unless_live_sql_contradicts_it() -> None:
    prepared = {"mapping_sql": _STALE_SQL, "raw_mapping_sql": _STALE_SQL, "compiled_mapping_sql": _CURRENT_SQL}
    # Live authored SQL becomes raw_mapping_sql during validation and wins.
    authored = merge_workspace_overlay(prepared, _live(mapping_sql="SELECT 1", compiled_mapping_sql=_CURRENT_SQL))
    assert (authored.mapping_sql, authored.raw_mapping_sql) == ("SELECT 1", "SELECT 1")
    # A live snapshot without mapping SQL keeps the prepared authored SQL.
    assert merge_workspace_overlay(prepared, _live()).raw_mapping_sql == _STALE_SQL
    # A prepared copy equal to the live SQL is not stale.
    same = {"raw_mapping_sql": _CURRENT_SQL}
    assert merge_workspace_overlay(same, _live(mapping_sql=_CURRENT_SQL, compiled_mapping_sql=_CURRENT_SQL)
                                   ).raw_mapping_sql == _CURRENT_SQL


def test_reused_prepared_workspace_with_stale_raw_sql_passes_cte_hydration() -> None:
    from app.core.automap_cte_contract import hydrate_authored_cte_graph
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest
    prepared = {"mapping_sql": _STALE_SQL, "raw_mapping_sql": _STALE_SQL, "compiled_mapping_sql": _CURRENT_SQL}
    live = _live(mapping_sql=_CURRENT_SQL, compiled_mapping_sql=_CURRENT_SQL,
                 driving_relation_id="sql-cte:abc:statement:18/scope:0:JimsHH")
    cte = {"relation_id": "sql-cte:abc:statement:18/scope:0:JimsHH", "alias": "cte_jimshh",
           "kind": "DERIVED_SOURCE", "original_cte_name": "JimsHH",
           "sql_text": f"WITH JimsHH AS (\n  {_CTE_DEFINITION}\n) SELECT * FROM JimsHH",
           "definition_sql": _CTE_DEFINITION,
           "output_columns": [{"name": "LegacyCRMID"}, {"name": "HouseholdName"}]}
    graph = {"nodes": [{"relation_id": "D.S.ACCOUNTS", "alias": "accounts", "kind": "PHYSICAL_TABLE",
                        "table": {"database": "D", "schema": "S", "table": "ACCOUNTS"},
                        "output_columns": [{"name": "ACCOUNTID"}]}, cte]}

    def request(workspace):
        return STTMBuilderEnvelopeRequest.model_validate({
            "operation": "sttm.auto_map", "data": {"intent": "AUTO_MAP"},
            "context": {"workspace_context": workspace.model_dump(mode="json", exclude_none=True),
                        "relation_graph": graph}})

    # Before the fix the merged workspace kept both SQL copies, which contradict.
    mixed = WorkbenchContextSnapshotV1.model_validate({**live.model_dump(exclude_unset=True), "raw_mapping_sql": _STALE_SQL})
    try:
        hydrate_authored_cte_graph(request(mixed))
    except ValueError as exc:
        assert "conflicts with the CTE graph" in str(exc)
    else:
        raise AssertionError("contradicting authored SQL copies must not hydrate")
    hydrated = hydrate_authored_cte_graph(request(merge_workspace_overlay(prepared, live)))
    node = hydrated.context.relation_graph.nodes[-1]
    assert [column["name"] for column in node.output_columns] == ["LegacyCRMID", "HouseholdName"]
    assert node.dependency_hash


def test_build_runs_semantic_and_learning_in_parallel_when_enabled() -> None:
    barrier = threading.Barrier(2)

    class _Semantic:
        def refresh_bundle(self, _request):
            raise AssertionError("leased semantic refresh should be used")

    class _Learning:
        def get_comprehensive_learning_context(self, **_kwargs):
            barrier.wait(timeout=1)
            time.sleep(0.01)
            return SimpleNamespace(
                learning_context_id="learning_1",
                learning_context_hash="learning_hash",
            )

    service = PreparedWorkspaceContextService.__new__(
        PreparedWorkspaceContextService
    )
    service._settings = SimpleNamespace(prepare_parallel_v1=True)
    service._settings.prepared_context_l1_idle_seconds = 3600
    service._access_fingerprint = 'parallel_test'
    service._semantic_service = _Semantic()
    service._learning_service = _Learning()

    def semantic_refresh(_request):
        barrier.wait(timeout=1)
        time.sleep(0.01)
        return SimpleNamespace(
            bundle_id="bundle_1",
            bundle_hash="bundle_hash",
            registry_version="registry_1",
        )

    service._semantic_refresh = semantic_refresh
    request = PreparedWorkspaceContextRequest.model_validate(
        {
            "workspace": {
                "project_id": "project_1",
                "sttm_id": "sttm_1",
                "source_tables": [
                    {"database": "DB", "schema": "SCH", "table": "SOURCE"}
                ],
                "target_table": {
                    "database": "DB",
                    "schema": "SCH",
                    "table": "TARGET",
                },
            }
        }
    )

    result = service._build(
        request,
        workspace_context_id="wctx_1",
        workspace_context_hash="hash_1",
    )

    assert result.status == "ready"
    assert result.semantic_bundle_id == "bundle_1"
    assert result.learning_context_id == "learning_1"


def test_current_prepare_timing_does_not_relabel_historical_build_cost():
    from unittest.mock import Mock
    from app.core.prepared_context import PreparedWorkspaceContextService
    from app.schema.prepared_context import PreparedWorkspaceContextResponse
    service = PreparedWorkspaceContextService.__new__(PreparedWorkspaceContextService)
    response = PreparedWorkspaceContextResponse(workspace_context_id='context', workspace_context_hash='hash',
        workspace_version='v1', cache_status='l2', stage_timings_ms={'total':42000})
    response._automap_context = {'evidence_index':{'targets':{}}}
    service._prepare = Mock(return_value=response)
    result = service.prepare(Mock())
    assert result.stage_timings_ms == {'total':42000}
    assert 0 <= result.request_timings_ms['total'] < 42000
    assert result._automap_context == response._automap_context
    assert response.request_timings_ms == {}
