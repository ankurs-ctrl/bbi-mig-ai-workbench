"""Bounded per-target Search fallback with independent same-caller sessions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy

# Upper bound for one fallback fan-out; also the largest caller lease pool.
FALLBACK_MAX_WORKERS = 8


def discover_fallback(service, *, target_columns, **options):
    from app.core.mapping_search import MappingSearchService
    settings = service._settings
    workers = max(1, min(getattr(settings, 'automap_fast_max_in_flight', 8), len(target_columns), FALLBACK_MAX_WORKERS))
    factory = getattr(service, '_parallel_session_factory', None)
    if factory is None and getattr(settings, 'automap_local_sso_enabled', False):
        from app.core.automap_local_session import local_session
        factory = lambda: local_session(settings)
    if factory is None:
        # SPCS same-caller OAuth lease, never a shared request Snowpark session.
        context = getattr(service._session, '_workbench_search_context', None)
        if isinstance(context, dict) and context.get('token') and context.get('role'):
            from app.core.snowflake import caller_write_lease
            from app.core.warehouse_routing import WarehouseWorkload
            @contextmanager
            def factory():
                # Size the caller pool to this fan-out; a smaller pool made the
                # workers time out waiting on each other ("lease capacity exhausted").
                with caller_write_lease(settings, context['token'], context['role'],
                                        WarehouseWorkload.CONTROL, reusable=True, maximum=workers) as client:
                    yield client.session
    if factory is None or len(target_columns) <= 1:
        result = MappingSearchService(service._session, settings).discover(target_columns=target_columns, **options)
        result['diagnostics']['parallel_fallback'] = False
        return result

    def one(target):
        try:
            with factory() as session:
                return MappingSearchService(session, settings).discover(target_columns=[target], **options)
        except Exception as exc:
            # Fallback Search is optional evidence: a lease or Search failure
            # degrades only this target instead of failing the whole Auto-map job.
            return {'evidence': [], 'source_candidates': {},
                    'diagnostics': {'errors': [f'{target}: {type(exc).__name__}: {exc}'[:300]]}}

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(one, target_columns))
    evidence, candidates = {}, {}
    diagnostics = {'parallel_fallback': True, 'errors': [], 'rejected_ids': [],
                   'source_candidate_counts': {}, 'query_count': 0, 'returned_hit_count': 0,
                   'returned_id_count': 0, 'canonical_read_count': 0}
    for result in results:
        candidates.update(result.get('source_candidates') or {})
        for item in result.get('evidence') or []:
            identity = item.get('knowledge_id') or item.get('pattern_id')
            if identity not in evidence:
                evidence[identity] = deepcopy(item)
            else:
                evidence[identity]['target_columns'] = sorted(set(evidence[identity].get('target_columns') or []) | set(item.get('target_columns') or []))
        child = result.get('diagnostics') or {}
        for key in ('query_count', 'returned_hit_count', 'returned_id_count', 'canonical_read_count'):
            diagnostics[key] += child.get(key) or 0
        for key in ('errors', 'rejected_ids'):
            diagnostics[key].extend(child.get(key) or [])
        diagnostics['source_candidate_counts'].update(child.get('source_candidate_counts') or {})
    diagnostics['status'] = 'degraded' if diagnostics['errors'] else 'available' if evidence or any(candidates.values()) else 'no_match'
    return {'evidence': list(evidence.values()), 'source_candidates': candidates, 'diagnostics': diagnostics}
