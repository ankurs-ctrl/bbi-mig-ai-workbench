"""Packet-scoped read receipts; missing receipts require human review."""


def citation_deficits(candidate, *, source_ids, evidence_ids, value_ids, has_precedents=False):
    allowed = set(source_ids) | set(value_ids) | set(evidence_ids) | {'fir:' + value for value in evidence_ids}
    basis = candidate.decision_basis or {}
    cited = set(basis.get('citations') or [])
    deficits = []
    if cited - allowed:
        deficits.append('invalid evidence citation: IDs are outside this target packet')
    if not cited & allowed:
        deficits.append('No valid packet citation; human review required')
    if has_precedents and not candidate.precedent_decision:
        deficits.append('Precedents were supplied without a precedent_decision')
    if cited and not basis.get('semantic_reason'):
        deficits.append('A one-line semantic reason is required with citations')
    return deficits


def source_record_id(reference):
    """A record handle uses identifier names; SQL quoting stays in source_ref."""
    from sqlglot import exp, parse_one
    column = parse_one(reference, read='snowflake', into=exp.Column)
    if not isinstance(column, exp.Column) or column.is_star or len(column.parts) < 2:
        raise ValueError('Expected a qualified source identity')
    return 'src:' + '.'.join(part.name for part in column.parts)
