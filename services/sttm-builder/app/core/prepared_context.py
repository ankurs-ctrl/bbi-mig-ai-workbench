from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from copy import deepcopy
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from snowflake.snowpark import Session

from app.core.config import Settings
from app.core.learning_retrieval import LearningRetrievalService
from app.core.performance import increment, observe
from app.core.semantic_context import SemanticContextService
from app.schema.prepared_context import (
    PreparedWorkspaceContextRequest,
    PreparedWorkspaceContextResponse,
)
from app.schema.semantic_context import SemanticContextRefreshRequest, SemanticLevel

logger = logging.getLogger(__name__)

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, PreparedWorkspaceContextResponse]] = {}
_HYDRATED_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_INFLIGHT: dict[str, threading.Event] = {}
_FIR_EPOCH_CACHE: dict[str, tuple[float, str]] = {}
_SEMANTIC_SELECTION_CACHE: dict[str, tuple[float, Any]] = {}
_SEMANTIC_SELECTION_GENERATION = 0
_SEMANTIC_SELECTION_LOCK = threading.RLock()
_SEMANTIC_BUILD_LOCKS = tuple(threading.Lock() for _ in range(32))


def merge_workspace_overlay(
    prepared_workspace: Any,
    live_workspace: Any,
) -> Any:
    """Merge a current UI snapshot over an immutable prepared baseline."""

    if live_workspace is None:
        return prepared_workspace

    def as_plain_mapping(value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if hasattr(value, "model_dump"):
            # Omitted fields retain the baseline; explicit null clears it.
            return value.model_dump(mode="python", exclude_unset=True)
        if isinstance(value, Mapping):
            return dict(value)
        return {}

    def merge(base: Any, overlay: Any) -> Any:
        if isinstance(base, Mapping) and isinstance(overlay, Mapping):
            result = dict(base)
            for key, value in overlay.items():
                result[key] = merge(result.get(key), value)
            return result
        # Lists and scalar values are complete current-state replacements.
        return overlay

    base = as_plain_mapping(prepared_workspace)
    live = as_plain_mapping(live_workspace)
    # mapping_sql and raw_mapping_sql carry one authored SQL. A live snapshot that
    # states the current SQL makes a different prepared copy of the other stale;
    # validation then derives raw_mapping_sql from the live SQL alone.
    if ("mapping_sql" in live and "raw_mapping_sql" not in live
            and base.get("raw_mapping_sql") not in (None, live.get("mapping_sql"))):
        base.pop("raw_mapping_sql", None)
    merged = merge(base, live)
    live_type = type(live_workspace)
    if hasattr(live_type, "model_validate"):
        return live_type.model_validate(merged)
    return merged


def invalidate_prepared_workspace_context_cache() -> None:
    global _SEMANTIC_SELECTION_GENERATION
    with _CACHE_LOCK:
        _CACHE.clear()
        _HYDRATED_CACHE.clear()
        _FIR_EPOCH_CACHE.clear()
    with _SEMANTIC_SELECTION_LOCK:
        _SEMANTIC_SELECTION_GENERATION += 1
        _SEMANTIC_SELECTION_CACHE.clear()


class PreparedWorkspaceContextService:
    """Build and hydrate one immutable handle for an exact mapping workspace."""

    def __init__(
        self,
        *,
        session: Session,
        settings: Settings,
        semantic_service: SemanticContextService,
        learning_service: LearningRetrievalService,
        access_scope: str,
        semantic_refresh=None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._semantic_service = semantic_service
        self._semantic_refresh = semantic_refresh
        self._learning_service = learning_service
        self._table = settings.qualify_table_name(
            settings.snowflake_prepared_workspace_contexts_table
        )
        self._access_fingerprint = hashlib.sha256(
            access_scope.encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _quote(value: Any) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    def _dependency_payload(
        self, request: PreparedWorkspaceContextRequest
    ) -> dict[str, Any]:
        workspace = request.workspace
        mapping_sql = (
            workspace.raw_mapping_sql
            or ""
        )
        from app.core.automap_prepared_evidence import REVISION_POLICY_VERSION, evidence_inputs
        return {
            "automap_evidence_revision_policy": REVISION_POLICY_VERSION,
            "access": self._access_fingerprint,
            "source_set_hash": workspace.source_set_hash,
            "derived_set_hash": workspace.derived_set_hash,
            "selected_columns": workspace.selected_columns_by_table,
            "driving_relation_id": workspace.driving_relation_id,
            "derived_sources": [
                item.model_dump(mode="json", exclude_none=True)
                for item in workspace.derived_sources
            ],
            "relationships": workspace.relationships,
            "relation_graph": workspace.relation_graph,
            "driving_table": (
                workspace.driving_table.qualified_name
                if workspace.driving_table
                else None
            ),
            "target_table": (
                workspace.target_table.qualified_name
                if workspace.target_table
                else None
            ),
            "mapping_intent": workspace.mapping_intent or {},
            "mapping_rows": [
                {"target_column": row.target_column, "target_type": row.target_type}
                for row in workspace.mapping_rows
            ],
            "filters": workspace.filters.model_dump(mode="json"),
            "mapping_sql_hash": hashlib.sha256(
                mapping_sql.encode("utf-8")
            ).hexdigest() if mapping_sql else None,
            "legacy_authored_sql": evidence_inputs(workspace)['legacy_authored_sql'],
            "document_index_version": request.document_index_version,
            "source_contract_version": request.source_contract_version,
            "semantic_registry_version": request.semantic_registry_version,
            "fir_epoch": request.fir_epoch,
            "precedent_version": request.precedent_version,
            "correction_version": request.correction_version,
            "project_id": workspace.project_id,
            "sttm_id": workspace.sttm_id,
        }

    def _identity(
        self, request: PreparedWorkspaceContextRequest
    ) -> tuple[str, str]:
        payload = json.dumps(
            self._dependency_payload(request),
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return f"wctx_{digest[:20]}", digest

    def _resolve_fir_epoch(
        self, request: PreparedWorkspaceContextRequest
    ) -> PreparedWorkspaceContextRequest:
        """Resolve a durable FIR version only when a context is being prepared.

        Warm assistant turns hydrate the prepared handle and never execute this
        query. New mappings and explicit refreshes include the current pattern
        epoch in the dependency hash, so an older L2 context cannot hide newly
        uploaded or corrected target-column evidence after a replica restart.
        """
        if request.fir_epoch or not self._settings.fir_target_mapping_patterns_v2:
            return request
        target_table = (
            request.workspace.target_table.qualified_name
            if request.workspace.target_table
            else ""
        )
        project_id = str(request.workspace.project_id or "")
        target_scoped_invalidation = bool(
            getattr(
                self._settings,
                "target_scoped_cache_invalidation_v1",
                True,
            )
        )
        epoch_scope = (
            f"{project_id}:{target_table.upper()}"
            if target_scoped_invalidation
            else "global"
        )
        # Module caches are shared across sessions, accounts and replicas' roles.
        epoch_scope = json.dumps([
            getattr(self._settings, "snowflake_account", ""),
            self._settings.qualify_table_name(self._settings.snowflake_target_mapping_patterns_table),
            getattr(self, "_access_fingerprint", ""), epoch_scope,
        ], separators=(",", ":"))
        with _CACHE_LOCK:
            cached_epoch = _FIR_EPOCH_CACHE.get(epoch_scope)
            if (
                cached_epoch is not None
                and time.monotonic() - cached_epoch[0]
                <= self._settings.prepared_context_l1_idle_seconds
            ):
                return request.model_copy(update={"fir_epoch": cached_epoch[1]})
        table_name = self._settings.qualify_table_name(
            self._settings.snowflake_target_mapping_patterns_table
        )
        scope_predicate = ""
        if target_scoped_invalidation and target_table:
            scope_predicate = (
                f"AND UPPER(TARGET_TABLE) = {self._quote(target_table.upper())} "
                f"AND (PROJECT_ID IS NULL OR TO_VARCHAR(PROJECT_ID) = "
                f"{self._quote(project_id)})"
            )
        try:
            rows = self._session.sql(
                f"""
                SELECT
                    COALESCE(TO_VARCHAR(MAX(UPDATED_AT)), 'empty')
                    || ':' || TO_VARCHAR(COUNT(*)) AS FIR_EPOCH
                FROM {table_name}
                WHERE STATUS = 'active'
                  {scope_predicate}
                """
            ).collect()
            epoch = (
                str(rows[0].as_dict().get("FIR_EPOCH") or "empty:0")
                if rows
                else "empty:0"
            )
            with _CACHE_LOCK:
                _FIR_EPOCH_CACHE[epoch_scope] = (time.monotonic(), epoch)
            return request.model_copy(update={"fir_epoch": epoch})
        except Exception as exc:
            logger.warning("Unable to resolve target-pattern FIR epoch: %s", exc)
            # An unavailable version must never reuse a previously cached snapshot.
            from uuid import uuid4
            return request.model_copy(update={"fir_epoch": f"unavailable:{uuid4().hex}"})

    def prepare(
        self, request: PreparedWorkspaceContextRequest
    ) -> PreparedWorkspaceContextResponse:
        started = time.perf_counter()
        try:
            response = self._prepare(request)
        except Exception:
            observe("prepared_context.request.failed", (time.perf_counter() - started) * 1000)
            raise
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        observe("prepared_context.request.total", elapsed)
        # Historical build timings remain backward compatible; do not present
        # them as the current cache hydration cost.
        return response.model_copy(update={'request_timings_ms': {'total': elapsed}})

    def _prepare(
        self, request: PreparedWorkspaceContextRequest
    ) -> PreparedWorkspaceContextResponse:
        # Resolve the pipeline-published version before considering any L1/L2 hit.
        model = getattr(getattr(self, "_semantic_service", None), "_semantic_model_service", None)
        resolver = getattr(model, "published_registry_version", None)
        tables = list(request.workspace.source_tables)
        if request.workspace.target_table and request.workspace.target_table not in tables:
            tables.append(request.workspace.target_table)
        # Include physical inputs retained by selected CTE dependency closures.
        from app.schema.sttm_builder import TableRef
        for derived in request.workspace.derived_sources:
            for item in derived.base_source_tables:
                table = TableRef.model_validate(item) if isinstance(item, dict) else item
                if table not in tables:
                    tables.append(table)
        version = resolver(self._session, tables) if callable(resolver) else None
        if not isinstance(version, str) or not version:
            from uuid import uuid4
            request = request.model_copy(update={"force": True, "semantic_registry_version": "unavailable:" + uuid4().hex})
        else:
            request = request.model_copy(update={"semantic_registry_version": version})
        request = self._resolve_fir_epoch(request)
        workspace_context_id, workspace_context_hash = self._identity(request)
        cache_key = f"{self._access_fingerprint}:{workspace_context_hash}"
        if not request.force:
            hit = self._l1(cache_key)
            if hit is not None:
                increment("prepared_context.cache.l1_hit")
                return hit
            increment("prepared_context.cache.l1_miss")
            durable = self.get(workspace_context_id)
            if (
                durable is not None
                and durable.workspace_context_hash == workspace_context_hash
            ):
                durable.cache_status = "l2"
                durable.cache_source = "durable"
                durable.cache_persisted = True
                increment("prepared_context.cache.l2_hit")
                with _CACHE_LOCK:
                    _CACHE[cache_key] = (
                        time.monotonic(),
                        durable.model_copy(deep=True),
                    )
                return durable
            increment("prepared_context.cache.l2_miss")

        waiter: threading.Event | None = None
        owns_build = True
        if self._settings.context_singleflight_v1:
            with _CACHE_LOCK:
                waiter = _INFLIGHT.get(cache_key)
                if waiter is None:
                    waiter = threading.Event()
                    _INFLIGHT[cache_key] = waiter
                else:
                    owns_build = False
        if not owns_build:
            increment("prepared_context.singleflight.waiter")
            assert waiter is not None
            waiter.wait(timeout=180)
            hit = self._l1(cache_key)
            if hit is not None:
                hit.cache_status = "coalesced"
                hit.cache_source = "coalesced"
                return hit
            increment("prepared_context.singleflight.timeout")

        try:
            result = self._build(
                request,
                workspace_context_id=workspace_context_id,
                workspace_context_hash=workspace_context_hash,
            )
            workspace_payload = request.workspace.model_dump(mode="json")
            workspace_payload["conversation_history"] = []
            workspace_payload["assistant_memory"] = None
            workspace_payload["auto_map_outcome"] = None
            workspace_payload["_prepared_semantic_context"] = result._semantic_context
            workspace_payload["_prepared_automap_context"] = result._automap_context
            result.cache_persisted = self._persist(
                result,
                workspace=workspace_payload,
                dependency_manifest=self._dependency_payload(request),
            )
            if not result.cache_persisted:
                result.warnings.append(
                    "prepared context is available on this replica, but durable cache persistence failed"
                )
            with _CACHE_LOCK:
                _CACHE[cache_key] = (
                    time.monotonic(),
                    result.model_copy(deep=True),
                )
                _HYDRATED_CACHE[
                    f"{self._access_fingerprint}:{workspace_context_id}"
                ] = (
                    time.monotonic(),
                    {
                        "prepared": result.model_dump(mode="json"),
                        "workspace": workspace_payload,
                    },
                )
            return result
        finally:
            if owns_build and self._settings.context_singleflight_v1:
                with _CACHE_LOCK:
                    event = _INFLIGHT.pop(cache_key, None)
                    if event:
                        event.set()

    def _l1(self, key: str) -> PreparedWorkspaceContextResponse | None:
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            if cached is None:
                return None
            touched_at, value = cached
            if (
                time.monotonic() - touched_at
                > self._settings.prepared_context_l1_idle_seconds
            ):
                _CACHE.pop(key, None)
                return None
            _CACHE[key] = (time.monotonic(), value)
            result = value.model_copy(deep=True)
        result.cache_status = "l1"
        result.cache_source = "memory"
        return result

    def _build(
        self,
        request: PreparedWorkspaceContextRequest,
        *,
        workspace_context_id: str,
        workspace_context_hash: str,
    ) -> PreparedWorkspaceContextResponse:
        started = time.perf_counter()
        timings: dict[str, float] = {}
        warnings: list[str] = []
        workspace = request.workspace

        semantic_request = SemanticContextRefreshRequest(
            project_id=workspace.project_id,
            workspace_derived_sources=workspace.derived_sources,
            selected_source_tables=workspace.source_tables,
            selected_derived_sources=workspace.selected_derived_source_ids(),
            target_table=workspace.target_table,
            relationships=workspace.relationships,
            selected_columns_by_table=workspace.selected_columns_by_table,
            requested_level=SemanticLevel.FULL_REGISTRY,
            force=request.force,
        )

        target_columns = sorted(
            {
                row.target_column
                for row in workspace.mapping_rows
                if row.target_column
            }
            | {
                column
                for table, columns in workspace.selected_columns_by_table.items()
                if workspace.target_table
                and table.upper() == workspace.target_table.qualified_name.upper()
                for column in columns
            }
        )
        def load_semantic():
            semantic_started = time.perf_counter()
            try:
                refresh = self._semantic_refresh or self._semantic_service.refresh_bundle
                return self._reuse_semantic_selection(semantic_request, request.semantic_registry_version, refresh), None, (
                    time.perf_counter() - semantic_started
                ) * 1000
            except Exception as exc:
                logger.warning("Prepared semantic context failed: %s", exc)
                return None, f"semantic context unavailable: {exc}", (
                    time.perf_counter() - semantic_started
                ) * 1000

        def load_learning():
            learning_started = time.perf_counter()
            if not (workspace.project_id and workspace.target_table):
                return None, None, (time.perf_counter() - learning_started) * 1000
            try:
                value = self._learning_service.get_comprehensive_learning_context(
                    project_id=workspace.project_id,
                    sttm_id=workspace.sttm_id,
                    source_tables=[
                        table.qualified_name for table in workspace.source_tables
                    ],
                    target_table=workspace.target_table.qualified_name,
                    target_columns=target_columns,
                    mapping_intent=workspace.mapping_intent,
                    context_key=workspace.context_key,
                    source_set_hash=workspace.source_set_hash,
                    derived_set_hash=workspace.derived_set_hash,
                    fir_epoch=request.fir_epoch,
                    milestone=workspace.milestone,
                    target_agent="AGT_STTM_BUILDER",
                )
                return value, None, (time.perf_counter() - learning_started) * 1000
            except Exception as exc:
                logger.warning("Prepared FIR context failed: %s", exc)
                return None, f"learning context unavailable: {exc}", (
                    time.perf_counter() - learning_started
                ) * 1000

        can_parallelize = bool(
            self._settings.prepare_parallel_v1
            and workspace.project_id
            and workspace.target_table
            and self._semantic_refresh is not None
        )
        if can_parallelize:
            with ThreadPoolExecutor(
                max_workers=2,
                thread_name_prefix="prepared-context",
            ) as executor:
                semantic_future = executor.submit(load_semantic)
                learning_future = executor.submit(load_learning)
                semantic, semantic_warning, timings["semantic"] = semantic_future.result()
                learning, learning_warning, timings["learning"] = learning_future.result()
            increment("prepared_context.parallel_build")
        else:
            semantic, semantic_warning, timings["semantic"] = load_semantic()
            learning, learning_warning, timings["learning"] = load_learning()
        if semantic_warning:
            warnings.append(semantic_warning)
        if learning_warning:
            warnings.append(learning_warning)
        timings["total"] = (time.perf_counter() - started) * 1000
        observe("prepared_context.build.semantic", timings["semantic"])
        observe("prepared_context.build.learning", timings["learning"])
        observe("prepared_context.build.total", timings["total"])
        increment("prepared_context.build")

        automap = {}
        automap_state = "not_applicable"
        if getattr(self._settings, "automap_fast_path_v1", False) and workspace.target_table and target_columns:
            try:
                from app.core.automap_prepared_evidence import build
                automap = build(workspace=workspace,
                    semantic_context=[item.model_dump(mode="json") if hasattr(item, "model_dump") else item
                        for item in (getattr(semantic, "semantic_context", None) or [])],
                    target_columns=target_columns, session=self._session,
                    settings=self._settings, learning_service=self._learning_service)
                automap_state = "ready"
            except Exception as exc:
                automap_state = "partial"
                warnings.append("Auto-map evidence preparation unavailable: " + type(exc).__name__)
            timings["automap"] = automap.get("preparation_ms", 0)

        readiness = {
            "semantic": semantic is not None,
            "learning": learning is not None or not bool(workspace.project_id),
            "precedent": learning is not None,
            "artifacts": True,
        }
        status = (
            "ready"
            if all(readiness.values())
            else "partial"
            if any(readiness.values())
            else "failed"
        )
        now = datetime.now(timezone.utc)
        response = PreparedWorkspaceContextResponse(
            workspace_context_id=workspace_context_id,
            workspace_context_hash=workspace_context_hash,
            workspace_version=workspace.context_version,
            semantic_bundle_id=semantic.bundle_id if semantic else None,
            semantic_bundle_hash=semantic.bundle_hash if semantic else None,
            semantic_registry_version=request.semantic_registry_version,
            learning_context_id=(
                learning.learning_context_id if learning else None
            ),
            learning_context_hash=(
                learning.learning_context_hash if learning else None
            ),
            fir_epoch=request.fir_epoch,
            precedent_version=request.precedent_version,
            correction_version=request.correction_version,
            artifact_refs=workspace.mapping_artifacts,
            status=status,
            cache_status="miss",
            cache_source="fresh",
            dependency_fingerprint=workspace_context_hash,
            readiness=readiness,
            automap_readiness={"version":"prepared-automap-v2", "status":automap_state,
                "revision":automap.get("input_revision"), "target_count":len(target_columns),
                "coverage":{target:(item.get("diagnostics") or {}).get("status", "available")
                    for target,item in ((automap.get("evidence_index") or {}).get("targets") or automap.get("discovery", {})).items()},
                "stage_timings_ms":{"automap":timings.get("automap",0)}},
            stage_timings_ms=timings,
            warnings=warnings,
            created_at=now,
            updated_at=now,
        )
        response._automap_context = automap
        response._semantic_context = [
            item.model_dump(mode="json") if hasattr(item, "model_dump") else item
            for item in (getattr(semantic, "semantic_context", None) or [])
        ]
        return response

    def _reuse_semantic_selection(self, request: SemanticContextRefreshRequest, registry_version: str | None, refresh):
        """Mapping-row/FIR changes do not change the semantic input identity."""
        from app.core.semantic_context import semantic_cache_generation
        registry_generation = semantic_cache_generation()
        with _SEMANTIC_SELECTION_LOCK:
            local_generation = _SEMANTIC_SELECTION_GENERATION
        identity = request.model_dump(mode="json", exclude={"force"})
        identity["registry_version"] = registry_version
        identity['invalidation_generation'] = [registry_generation, local_generation]
        key = f"{self._access_fingerprint}:" + hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()
        build_lock = _SEMANTIC_BUILD_LOCKS[int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % len(_SEMANTIC_BUILD_LOCKS)]
        with build_lock:
            now = time.monotonic()
            with _SEMANTIC_SELECTION_LOCK:
                cached = _SEMANTIC_SELECTION_CACHE.get(key)
            # Persisted derived IDs require service-level revision resolution.
            can_reuse = not request.selected_derived_sources or bool(request.workspace_derived_sources)
            if can_reuse and not request.force and cached and now - cached[0] <= self._settings.prepared_context_l1_idle_seconds:
                increment("prepared_context.semantic.selection_hit")
                return deepcopy(cached[1])
            # Selection-cache misses read current published assets, bypassing only
            # the bundle cache. refresh_bundle never triggers semantic generation.
            result = refresh(request.model_copy(update={"force": True}))
            with _SEMANTIC_SELECTION_LOCK:
                if len(_SEMANTIC_SELECTION_CACHE) >= 128:
                    oldest = min(_SEMANTIC_SELECTION_CACHE, key=lambda item: _SEMANTIC_SELECTION_CACHE[item][0])
                    _SEMANTIC_SELECTION_CACHE.pop(oldest, None)
                if local_generation == _SEMANTIC_SELECTION_GENERATION and registry_generation == semantic_cache_generation() and getattr(result, 'status', 'ready') not in {'partial','failed'}:
                    _SEMANTIC_SELECTION_CACHE[key] = (time.monotonic(), deepcopy(result))
            return result

    def get(
        self, workspace_context_id: str
    ) -> PreparedWorkspaceContextResponse | None:
        # A prepare response is usable immediately, even when the durable L2
        # table has not been bootstrapped yet or its MERGE is temporarily
        # unavailable.  Previously GET skipped this access-scoped L1 entry and
        # queried L2 directly, so POST /prepare could return `ready` and the
        # very next GET returned 404.
        hydrated_key = f"{self._access_fingerprint}:{workspace_context_id}"
        with _CACHE_LOCK:
            cached = _HYDRATED_CACHE.get(hydrated_key)
            if cached is not None:
                touched_at, payload = cached
                if (
                    time.monotonic() - touched_at
                    <= self._settings.prepared_context_l1_idle_seconds
                ):
                    _HYDRATED_CACHE[hydrated_key] = (
                        time.monotonic(),
                        payload,
                    )
                    prepared = payload.get("prepared")
                    if isinstance(prepared, dict):
                        result = PreparedWorkspaceContextResponse.model_validate(
                            prepared
                        )
                        result.cache_status = "l1"
                        result.cache_source = "memory"
                        return result
                else:
                    _HYDRATED_CACHE.pop(hydrated_key, None)
        try:
            rows = self._session.sql(
                f"""
                SELECT CONTEXT_PAYLOAD
                FROM {self._table}
                WHERE WORKSPACE_CONTEXT_ID = ?
                  AND ACCESS_FINGERPRINT = ?
                  AND STATUS <> 'deleted'
                ORDER BY UPDATED_AT DESC
                LIMIT 1
                """,
                params=[workspace_context_id, self._access_fingerprint],
            ).collect()
            if not rows:
                return None
            payload = rows[0].as_dict().get("CONTEXT_PAYLOAD")
            if isinstance(payload, str):
                payload = json.loads(payload)
            return (
                PreparedWorkspaceContextResponse.model_validate(payload)
                if isinstance(payload, dict)
                else None
            )
        except Exception as exc:
            logger.debug("Prepared workspace L2 unavailable: %s", exc)
            return None

    def hydrate(self, workspace_context_id: str) -> dict[str, Any] | None:
        """Return access-checked internal context for an agent invocation."""
        hydrated_key = f"{self._access_fingerprint}:{workspace_context_id}"
        with _CACHE_LOCK:
            cached = _HYDRATED_CACHE.get(hydrated_key)
            if cached is not None:
                touched_at, cached_payload = cached
                if (
                    time.monotonic() - touched_at
                    <= self._settings.prepared_context_l1_idle_seconds
                ):
                    _HYDRATED_CACHE[hydrated_key] = (
                        time.monotonic(),
                        cached_payload,
                    )
                    payload = json.loads(json.dumps(cached_payload, default=str))
                else:
                    _HYDRATED_CACHE.pop(hydrated_key, None)
                    payload = None
            else:
                payload = None
        if isinstance(payload, dict):
            public = PreparedWorkspaceContextResponse.model_validate(
                payload.get("prepared")
            )
            learning = None
            if public.learning_context_id:
                learning = self._learning_service.get_prepared_learning_context(
                    learning_context_id=public.learning_context_id,
                    learning_context_hash=public.learning_context_hash,
                )
            return {
                "prepared": public,
                "workspace": payload.get("workspace"),
                "learning_context": learning,
            }
        try:
            rows = self._session.sql(
                f"""
                SELECT CONTEXT_PAYLOAD
                FROM {self._table}
                WHERE WORKSPACE_CONTEXT_ID = ?
                  AND ACCESS_FINGERPRINT = ?
                  AND STATUS <> 'deleted'
                ORDER BY UPDATED_AT DESC
                LIMIT 1
                """,
                params=[workspace_context_id, self._access_fingerprint],
            ).collect()
            if not rows:
                return None
            payload = rows[0].as_dict().get("CONTEXT_PAYLOAD")
            if isinstance(payload, str):
                payload = json.loads(payload)
            if not isinstance(payload, dict):
                return None
            public = PreparedWorkspaceContextResponse.model_validate(payload)
            workspace = payload.get("_workspace_snapshot")
            if not isinstance(workspace, dict):
                return None
            with _CACHE_LOCK:
                _HYDRATED_CACHE[hydrated_key] = (
                    time.monotonic(),
                    {
                        "prepared": public.model_dump(mode="json"),
                        "workspace": workspace,
                    },
                )
            learning = None
            if public.learning_context_id:
                learning = self._learning_service.get_prepared_learning_context(
                    learning_context_id=public.learning_context_id,
                    learning_context_hash=public.learning_context_hash,
                )
            return {
                "prepared": public,
                "workspace": workspace,
                "learning_context": learning,
            }
        except Exception as exc:
            logger.debug("Prepared workspace handle hydration unavailable: %s", exc)
            return None

    def _persist(
        self,
        context: PreparedWorkspaceContextResponse,
        *,
        workspace: dict[str, Any],
        dependency_manifest: dict[str, Any],
    ) -> bool:
        if not self._settings.prepared_context_cache_v2:
            increment("prepared_context.cache.persist_disabled")
            return False
        started = time.perf_counter()
        try:
            context_payload = context.model_dump(mode="json")
            context_payload["_workspace_snapshot"] = workspace
            context_payload["_dependency_manifest"] = dependency_manifest
            payload = json.dumps(
                context_payload,
                sort_keys=True,
                default=str,
                separators=(",", ":"),
            )
            self._session.sql(
                f"""
                MERGE INTO {self._table} target
                USING (
                    SELECT
                        ? AS WORKSPACE_CONTEXT_ID,
                        ? AS WORKSPACE_CONTEXT_HASH,
                        ? AS ACCESS_FINGERPRINT,
                        ? AS STATUS,
                        PARSE_JSON(?) AS CONTEXT_PAYLOAD
                ) source
                ON target.WORKSPACE_CONTEXT_ID = source.WORKSPACE_CONTEXT_ID
                   AND target.ACCESS_FINGERPRINT = source.ACCESS_FINGERPRINT
                WHEN MATCHED THEN UPDATE SET
                    WORKSPACE_CONTEXT_HASH = source.WORKSPACE_CONTEXT_HASH,
                    STATUS = source.STATUS,
                    CONTEXT_PAYLOAD = source.CONTEXT_PAYLOAD,
                    LAST_ACCESSED_AT = CURRENT_TIMESTAMP(),
                    UPDATED_AT = CURRENT_TIMESTAMP()
                WHEN NOT MATCHED THEN INSERT (
                    WORKSPACE_CONTEXT_ID, WORKSPACE_CONTEXT_HASH,
                    ACCESS_FINGERPRINT, STATUS, CONTEXT_PAYLOAD,
                    CREATED_AT, LAST_ACCESSED_AT, UPDATED_AT
                ) VALUES (
                    source.WORKSPACE_CONTEXT_ID, source.WORKSPACE_CONTEXT_HASH,
                    source.ACCESS_FINGERPRINT, source.STATUS, source.CONTEXT_PAYLOAD,
                    CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP()
                )
                """,
                params=[
                    context.workspace_context_id,
                    context.workspace_context_hash,
                    self._access_fingerprint,
                    context.status,
                    payload,
                ],
            ).collect()
            increment("prepared_context.cache.persist_success")
            return True
        except Exception as exc:
            increment("prepared_context.cache.persist_failure")
            logger.error(
                "Unable to persist prepared workspace context id=%s caller_rights=%s: %s",
                context.workspace_context_id,
                self._settings.spcs_execute_as_caller_enabled,
                exc,
            )
            return False
        finally:
            observe(
                "prepared_context.cache.persist",
                (time.perf_counter() - started) * 1000,
            )
