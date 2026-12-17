-- Trusted semantic discovery creates immutable, project-independent contexts.
-- Dispatch is bounded and uses the same native runner and persisted receipts as uploads.
CREATE OR REPLACE PROCEDURE __STTM_METADATA_NAMESPACE__.SP_FIR_PRECOMPUTE_PERMUTATIONS(
    "OPTIONS" VARIANT DEFAULT NULL
)
RETURNS VARIANT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.12'
PACKAGES = ('snowflake-snowpark-python')
HANDLER = 'precompute_permutations'
EXECUTE AS CALLER
AS
$$
import hashlib
import json
import time

META_NS = '__STTM_METADATA_NAMESPACE__'
SEM_NS = '__SEMANTIC_REGISTRY_NAMESPACE__'
TABLE_OBJECT = '__SEMANTIC_TABLE_VIEWS_OBJECT__'
COLUMN_OBJECT = '__SEMANTIC_COLUMN_VIEWS_OBJECT__'
MAX_TABLES = 1000
MAX_COLUMNS = 1000


def _object(name):
    return name if name.count('.') == 2 else f'{SEM_NS}.{name}'


def _json(value, default):
    return json.loads(value) if isinstance(value, str) else (default if value is None else value)


def _rows(session, sql, params=None):
    return [row.as_dict() for row in session.sql(sql, params or []).collect()]


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def _stable_hash(values):
    return _hash(sorted({str(value).strip().upper() for value in values if str(value).strip()}))


def _context_variant(source_tables, target_fqn=None, milestone='before_auto_map',
                     scope_type=None, scope_identity=None, candidate_tables=None):
    sources = sorted(set(source_tables))
    return dict(source_tables=sources, target_fqn=target_fqn, milestone=milestone,
                source_set_hash=_stable_hash(sources), derived_set_hash=_stable_hash([]),
                derived_source_ids=[], scope_type=scope_type, scope_identity=scope_identity,
                scope_key='scope_' + _hash([scope_type, scope_identity, milestone])[:40]
                    if scope_type and scope_identity else None,
                candidate_tables=sorted(set(candidate_tables or [])))


def _consume_precompute_streams(session, namespace):
    # Only dedicated wakeup offsets; immutable contexts survive failed dispatch.
    for stream in ('STM_FIR_PRECOMPUTE_SEM_TABLE_VIEWS', 'STM_FIR_PRECOMPUTE_SEM_COLUMN_VIEWS',
                   'STM_FIR_PRECOMPUTE_SEMANTIC_VERSIONS'):
        session.sql(f"INSERT INTO {namespace}.TBL_FIR_STREAM_DRAIN (STREAM_NAME,DRAINED_AT) "
                    f"SELECT ?,CURRENT_TIMESTAMP() FROM {namespace}.{stream} WHERE 0=1", [stream]).collect()


def _get_all_semantic_views_with_relationships(session, namespace):
    rows = _rows(session, f'''SELECT VIEW_ID,FQN,DATABASE_NAME,SCHEMA_NAME,TABLE_NAME,
        SEMANTIC_VIEW,GENERATED_AT,COLUMN_COUNT FROM {_object(TABLE_OBJECT)} ORDER BY FQN LIMIT {MAX_TABLES + 1}''')
    if len(rows) > MAX_TABLES:
        raise ValueError('Semantic registry exceeds bounded discovery limit; no offsets advanced.')
    tables = {}
    for row in rows:
        fqn = str(row['FQN']).strip().upper()
        if not row['VIEW_ID'] or len(fqn.split('.')) != 3 or fqn in tables:
            raise ValueError('Semantic registry requires unique FQNs and version identities.')
        semantic = _json(row['SEMANTIC_VIEW'], {})
        columns = _rows(session, f'''SELECT * FROM {_object(COLUMN_OBJECT)}
            WHERE UPPER(DATABASE_NAME)=? AND UPPER(SCHEMA_NAME)=? AND UPPER(TABLE_NAME)=?
              AND TABLE_VIEW_ID=?
            ORDER BY COLUMN_NAME LIMIT {MAX_COLUMNS + 1}''', [*fqn.split('.'), str(row['VIEW_ID'])])
        if len(columns) > MAX_COLUMNS:
            raise ValueError('Column evidence exceeds bounded snapshot limit.')
        expected_count = row.get('COLUMN_COUNT')
        names = [str(column['COLUMN_NAME']) for column in columns]
        attributes = (semantic.get('semantic_model') or {}).get('attributes')
        expected_names = {str(attribute.get('name') or attribute.get('column_name') or '')
                          for attribute in attributes} if isinstance(attributes, list) else None
        if (expected_count is None or int(expected_count) <= 0 or len(columns) != int(expected_count)
                or len(set(names)) != len(names)
                or any(str(column.get('TABLE_VIEW_ID')) != str(row['VIEW_ID']) for column in columns)
                or (expected_names is not None and set(names) != expected_names)):
            raise ValueError('Incomplete or mixed-version semantic column inventory; retry discovery.')
        # Legacy curated rows have no trusted global provenance policy. Do not
        # import project-authored curation merely because PROJECT_IDS is empty.
        relationships = list(semantic.get('relationships') or [])
        for attribute in (semantic.get('semantic_model') or {}).get('attributes', []):
            for constraint in attribute.get('constraints', []):
                if isinstance(constraint, dict) and constraint.get('type') == 'FOREIGN_KEY':
                    relationships.append(dict(related_table=(constraint.get('references') or {}).get('table'),
                                              confidence=constraint.get('confidence', 'LOW')))
        tables[fqn] = dict(fqn=fqn, view_id=str(row['VIEW_ID']), generated_at=str(row['GENERATED_AT']),
                           table_semantic_view=semantic, column_semantics=columns,
                           curated_semantics=None, relationships=relationships)
    return tables


def _variants(tables):
    variants = []
    pairs = set()
    schemas = {}
    for fqn, table in tables.items():
        schema = '.'.join(fqn.split('.')[:2])
        schemas.setdefault(schema, []).append(fqn)
        variants.extend([_context_variant([fqn], milestone='selection_changed'),
                         _context_variant([], fqn, milestone='target_selected')])
        for relationship in table['relationships']:
            if str(relationship.get('confidence', 'LOW')).upper() not in ('HIGH', 'MEDIUM'):
                continue
            related = str(relationship.get('related_table') or relationship.get('right_table') or '').upper()
            # Unqualified names resolve only inside the exact database and schema.
            related = f'{schema}.{related}' if related and '.' not in related else related
            if related in tables and related != fqn:
                pairs.add(tuple(sorted((fqn, related))))
    adjacency = {}
    for left, right in sorted(pairs):
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
        for milestone in ('source_set_completed', 'join_completed', 'source_query_review'):
            variants.append(_context_variant([left, right], milestone=milestone,
                scope_type='table_set', scope_identity='|'.join((left, right))))
        for source, target in ((left, right), (right, left)):
            for milestone in ('target_selected', 'derived_source_planning', 'before_auto_map'):
                variants.append(_context_variant([source], target, milestone))
    for table, neighbors in sorted(adjacency.items()):
        group = sorted({table, *neighbors})
        if 3 <= len(group) <= 5:
            variants.append(_context_variant(group, milestone='source_set_completed'))
            for target in group:
                variants.append(_context_variant([item for item in group if item != target], target))
    for schema, candidates in sorted(schemas.items()):
        variants.append(_context_variant([], milestone='schema_browsed', scope_type='schema',
                                         scope_identity=schema, candidate_tables=candidates))
    return list({_hash(variant): variant for variant in variants}.values())


def _attach_precompute_lineage(session, namespace, variant, semantic_context, goals, manage_transaction=True):
    if not semantic_context or not goals:
        raise ValueError('Ready semantic evidence and active inference goals are prerequisites.')
    semantic_hash = _hash(semantic_context)
    identity_hash = _hash(dict(identity=variant, semantic_hash=semantic_hash))
    precompute_id = 'pre_' + identity_hash
    fir_id = 'prefir_' + identity_hash
    context_id = 'preevidence_' + identity_hash
    context_key = 'prectx_' + identity_hash
    readable_ids = ['evidence_' + _hash([context_key, item]) for item in semantic_context]
    payload = dict(kind='semantic_precomputation', identity=variant, semantic_context=semantic_context,
                   readable_evidence_ids=readable_ids, inference_ready=True, active_inference_goals=goals)
    serialized = json.dumps(payload, default=str)
    if len(serialized.encode('utf-8')) > 1000000:
        raise ValueError('Semantic context exceeds bounded snapshot byte limit; no offsets advanced.')
    if manage_transaction:
        session.sql('BEGIN TRANSACTION').collect()
    try:
        # Same trusted lock as runner admission serializes discovery retries.
        lock = session.sql(f"UPDATE {namespace}.TBL_FIR_AGENT_ADMISSION SET TOUCHED_AT=CURRENT_TIMESTAMP() "
                           "WHERE ADMISSION_KEY='agent'").collect()
        if not lock or int(lock[0][0]) != 1:
            raise ValueError('FIR admission lock prerequisite missing.')
        existing = _rows(session, f'SELECT PRECOMPUTE_ID FROM {namespace}.TBL_FIR_PRECOMPUTE_CONTEXTS WHERE PRECOMPUTE_ID=?', [precompute_id])
        if not existing:
            for evidence_id, item in zip(readable_ids, semantic_context):
                session.sql(f'''INSERT INTO {namespace}.TBL_FIR_EVIDENCE_ITEMS
                    (EVIDENCE_ID,SOURCE_TYPE,SOURCE_TABLE,SOURCE_RECORD_ID,TITLE,SUMMARY,
                     STRUCTURED_PAYLOAD,CONTEXT_KEY,SOURCE_HASH)
                    SELECT ?,'semantic_registry',?,?,?, ?,PARSE_JSON(?),?,?''',
                    [evidence_id, _object(TABLE_OBJECT), item['view_id'], 'Semantic definition: ' + item['fqn'],
                     'Pinned semantic registry snapshot', json.dumps(item, default=str), context_key, evidence_id]).collect()
            session.sql(f'''INSERT INTO {namespace}.TBL_FIR_CONTEXT_EVIDENCE
                (EVIDENCE_CONTEXT_ID,CONTEXT_KEY,SOURCE_TABLES,TARGET_TABLE,DERIVED_SOURCE_IDS,
                 MILESTONE,SEMANTIC_HASH,EVIDENCE_PAYLOAD,EVIDENCE_STATUS)
                SELECT ?,?,PARSE_JSON(?),?,PARSE_JSON('[]'),?,?,PARSE_JSON(?),'ready' ''',
                [context_id, context_key, json.dumps(variant['source_tables'] or variant['candidate_tables']),
                 variant['target_fqn'], variant['milestone'], semantic_hash, serialized]).collect()
            session.sql(f'''INSERT INTO {namespace}.TBL_AGENT_FIR_360
                (FIR_RECORD_ID,FIR_RECORD_KEY,SOURCE_TYPE,SOURCE_EVENT_TYPE,ENTITY_TYPE,
                 PROCESSING_STAGE,FEEDBACK_PAYLOAD,CONTEXT_KEY,MILESTONE,EVIDENCE_CONTEXT_ID)
                SELECT ?,?,'implicit','semantic.precomputed','semantic_context','pending',PARSE_JSON(?),?,?,?''',
                [fir_id, 'precompute|' + identity_hash, serialized, context_key, variant['milestone'], context_id]).collect()
            session.sql(f'''INSERT INTO {namespace}.TBL_FIR_PRECOMPUTE_CONTEXTS
                (PRECOMPUTE_ID,FIR_RECORD_ID,EVIDENCE_CONTEXT_ID,CONTEXT_KEY,SEMANTIC_HASH,SEMANTIC_SNAPSHOT)
                SELECT ?,?,?,?,?,PARSE_JSON(?)''',
                [precompute_id, fir_id, context_id, context_key, semantic_hash, serialized]).collect()
            rows = _rows(session, f'SELECT FIR_RECORD_ID FROM {namespace}.VW_FIR_PRECOMPUTE_ELIGIBLE WHERE PRECOMPUTE_ID=?', [precompute_id])
            if len(rows) != 1:
                raise ValueError('Prepared semantic context did not satisfy admission prerequisites.')
        elif len(existing) != 1:
            raise ValueError('Duplicate trusted semantic context identity.')
        if manage_transaction:
            session.sql('COMMIT').collect()
    except Exception:
        if manage_transaction:
            session.sql('ROLLBACK').collect()
        raise


def _invoke_fir_agent_for_precomputation(session, context):
    scope = dict(scope_kind='semantic_precomputation', precompute_id=context['PRECOMPUTE_ID'],
                 context_key=context['CONTEXT_KEY'], semantic_hash=context['SEMANTIC_HASH'])
    result = session.call(f'{META_NS}.SP_FIR_RUN_AGENT_NATIVE',
                          dict(task_type='semantic_precomputation', batch_size=1, precomputation_context=scope))
    return _json(result, {})


def _dispatch(session, limit):
    pending = _rows(session, f'''SELECT p.* FROM {META_NS}.VW_FIR_PRECOMPUTE_ELIGIBLE p
        LEFT JOIN (SELECT DISTINCT FIR_RECORD_ID FROM {META_NS}.VW_FIR_VERIFIED_OUTCOMES) o
          ON o.FIR_RECORD_ID=p.FIR_RECORD_ID
        WHERE p.STATUS IN ('ready','exhausted') AND (p.ATTEMPT_COUNT<3 OR o.FIR_RECORD_ID IS NOT NULL)
        ORDER BY p.ATTEMPT_COUNT,p.CREATED_AT,p.PRECOMPUTE_ID LIMIT ?''', [limit])
    results = []
    started = time.monotonic()
    for context in pending:
        if time.monotonic() - started >= 1500:
            break  # Leave durable backlog for the next unchanged schedule.
        try:
            receipt = _invoke_fir_agent_for_precomputation(session, context)
        except Exception as error:
            receipt = dict(status='failed', errors=[str(error)])
        # A successful procedure call is not a successful learning outcome.
        verified = _rows(session, f'''SELECT DISTINCT o.FIR_RECORD_ID
            FROM {META_NS}.VW_FIR_VERIFIED_OUTCOMES o
            WHERE o.FIR_RECORD_ID=? AND o.CONTEXT_KEY=?''',
            [context['FIR_RECORD_ID'], context['CONTEXT_KEY']])
        complete = (receipt.get('status') == 'success' and not receipt.get('errors')
                    and receipt.get('persisted_agent_outcomes_verified') is True
                    and receipt.get('scope_complete') is True
                    and receipt.get('total_evidence_count') == 1
                    and receipt.get('verified_evidence_count') == 1
                    and receipt.get('remaining_evidence_count') == 0 and len(verified) == 1)
        session.sql(f'''UPDATE {META_NS}.TBL_FIR_PRECOMPUTE_CONTEXTS
            SET STATUS=CASE WHEN ? OR STATUS='completed' THEN 'completed' WHEN ATTEMPT_COUNT>=3 THEN 'exhausted' ELSE 'ready' END,
                LAST_RESULT=PARSE_JSON(?) WHERE PRECOMPUTE_ID=?''',
            [complete, json.dumps(receipt, default=str), context['PRECOMPUTE_ID']]).collect()
        results.append(dict(precompute_id=context['PRECOMPUTE_ID'], complete=complete, receipt=receipt))
    counts = _rows(session, f'''SELECT COUNT(*) AS TOTAL,
        COUNT(CASE WHEN p.STATUS<>'completed' OR o.FIR_RECORD_ID IS NULL THEN 1 END) AS REMAINING
        FROM {META_NS}.TBL_FIR_PRECOMPUTE_CONTEXTS p
        LEFT JOIN (SELECT DISTINCT FIR_RECORD_ID FROM {META_NS}.VW_FIR_VERIFIED_OUTCOMES) o
          ON o.FIR_RECORD_ID=p.FIR_RECORD_ID''')[0]
    complete = counts['TOTAL'] > 0 and counts['REMAINING'] == 0
    failed = any(item['receipt'].get('status') in ('failed','agent_error','expired','rejected','scope_mismatch',
                                                 'scope_prerequisite_missing','budget_ledger_unavailable') for item in results)
    return dict(status='failed' if failed else 'success' if complete else 'scope_pending', scope_complete=complete,
                total_evidence_count=counts['TOTAL'], remaining_evidence_count=counts['REMAINING'], results=results)


def precompute_permutations(session, options=None):
    opts = _json(options, {})
    if not isinstance(opts, dict) or set(opts) - {'max_pairs_per_batch', 'skip_if_recent_days', 'dispatch_only', 'discovery_only'}:
        return dict(status='rejected', scope_complete=False, error='Unsupported precompute options.')
    if opts.get('dispatch_only') and opts.get('discovery_only'):
        return dict(status='rejected', scope_complete=False, error='Discovery and dispatch modes are exclusive.')
    limit = max(1, min(int(opts.get('max_pairs_per_batch', 10)), 10))
    if not opts.get('dispatch_only'):
        session.sql('BEGIN TRANSACTION').collect()
        try:
            # The stream boundary is not a repeatable-read snapshot. Discovery
            # pins each column inventory to its selected immutable table VIEW_ID.
            # A preparation error rolls back both evidence and stream consumption.
            _consume_precompute_streams(session, META_NS)
            # No document assets, workspace snapshots, or project inference reads.
            tables = _get_all_semantic_views_with_relationships(session, META_NS)
            goals = _rows(session, f"SELECT * FROM {META_NS}.TBL_FIR_INFERENCE_GOALS WHERE STATUS='active' AND VERSION='2.1'")
            variants = _variants(tables)
            if len(variants) > 10000:
                raise ValueError('Context discovery exceeds bounded inventory limit; no offsets advanced.')
            for variant in variants:
                fqns = sorted(set(variant['source_tables'] + variant['candidate_tables'] +
                                  ([variant['target_fqn']] if variant['target_fqn'] else [])))
                _attach_precompute_lineage(session, META_NS, variant, [tables[fqn] for fqn in fqns], goals,
                                           manage_transaction=False)
            session.sql('COMMIT').collect()
        except Exception:
            session.sql('ROLLBACK').collect()
            raise
    if opts.get('discovery_only'):
        return dict(status='evidence_ready', scope_complete=False)
    return _dispatch(session, limit)
$$;
