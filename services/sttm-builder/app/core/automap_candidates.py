"""Deterministic multi-signal ranking using reciprocal rank fusion."""
from collections import Counter
import math
import re
from app.core.mapping_contracts import column_identity


def tokens(text):
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', str(text or ''))
    return re.findall(r'[a-z0-9]+', text.lower())


def normalized(text):
    return ''.join(tokens(text))


def type_family(value):
    value = str(value or '').upper().split('(')[0]
    for family, names in {'number': ('NUMBER', 'DECIMAL', 'INTEGER', 'INT', 'FLOAT', 'DOUBLE', 'BIGINT'),
                          'text': ('VARCHAR', 'TEXT', 'STRING', 'CHAR'),
                          'time': ('TIMESTAMP', 'DATE', 'TIME'), 'boolean': ('BOOLEAN', 'BOOL')}.items():
        if any(value.startswith(name) for name in names):
            return family
    return value


def rank_candidates(target, catalog, *, forced_refs=(), connected_relations=(), limit=15):
    """Exact identifiers and SQL are never rewritten by retrieval scoring."""
    target_name = target.get('target_attribute') or target.get('name') or ''
    query = tokens(target_name + ' ' + str(target.get('target_description') or target.get('description') or ''))
    docs = [tokens(' | '.join([str(item.get('table_description') or ''), item['column'],
                              str(item.get('description') or ''), ' '.join(item.get('synonyms') or [])]))
            for item in catalog]
    frequency = Counter(token for doc in docs for token in set(doc))
    average = sum(map(len, docs)) / max(1, len(docs))
    forced = {column_identity(str(ref)) for ref in forced_refs}
    signals = {'name': {}, 'meaning': {}, 'type': {}, 'graph': {}}
    reasons = {}
    for index, (item, doc) in enumerate(zip(catalog, docs)):
        name = normalized(target_name)
        synonyms = [normalized(value) for value in item.get('synonyms') or []]
        match = 2 if name == normalized(item['column']) else 1 if name in synonyms else 0
        signals['name'][index] = match
        counts = Counter(doc)
        score = 0.0
        for term in set(query):
            count = counts[term]
            if count:
                idf = math.log(1 + (len(docs) - frequency[term] + .5) / (frequency[term] + .5))
                score += idf * count * 2.2 / (count + 1.2 * (.25 + .75 * len(doc) / max(1, average)))
        signals['meaning'][index] = score
        signals['type'][index] = int(bool(item.get('data_type')) and type_family(item['data_type']) == type_family(target.get('target_data_type')))
        signals['graph'][index] = int(item['table_fqn'] in connected_relations)
        reasons[index] = ['exact name' if match == 2 else 'synonym'] if match else []
        if score:
            reasons[index].append('description match')
    scores = Counter()
    for signal, values in signals.items():
        ranked = sorted((i for i in values if values[i] > 0), key=lambda i: (-values[i], catalog[i]['record_id']))
        # Equal scores share rank; arbitrary identifier order cannot create relevance.
        previous, rank = None, 0
        for position, index in enumerate(ranked, 1):
            if previous != values[index]:
                previous, rank = values[index], position
            scores[index] += (2 if signal == 'meaning' else 1) / (60 + rank)
    forced_indexes = set()
    for index, item in enumerate(catalog):
        if column_identity(item.get('source_ref') or f"{item['table_fqn']}.{item['column']}") in forced:
            forced_indexes.add(index)
            reasons[index].insert(0, 'applicable precedent')
    ordered = sorted(range(len(catalog)), key=lambda i: (i not in forced_indexes, -scores[i], catalog[i]['record_id']))
    return [{**catalog[i], 'rank_score': scores[i], 'rank_reason': ', '.join(reasons[i]) or 'type/graph context'}
            for i in ordered[:max(limit, len(forced_indexes))]]
