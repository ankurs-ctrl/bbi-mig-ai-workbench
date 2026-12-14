"""Prove direct physical-column lineage through SELECT/CTE scopes only."""
from __future__ import annotations

from sqlglot import exp, parse, parse_one
from sqlglot.optimizer.scope import Scope, build_scope


def identifier_key(identifier: exp.Identifier) -> str:
    return identifier.name if identifier.args.get('quoted') else identifier.name.upper()


def direct_output_bindings(sql: str, outputs: list[dict]) -> dict[tuple[str, ...], list[str]]:
    """Map physical identity to exposed output SQL; transformations never qualify."""
    try:
        statements = parse(sql, read='snowflake')
        if len(statements) != 1 or any(with_clause.args.get('recursive') for with_clause in statements[0].find_all(exp.With)):
            return {}
        physical_tables = [tuple(identifier_key(part) for part in table.parts)
                           for table in statements[0].find_all(exp.Table) if table.catalog and table.db]
        if len(physical_tables) != len(set(physical_tables)):
            return {}
        root = build_scope(statements[0])
    except Exception:
        return {}

    def resolve(scope: Scope, name: exp.Identifier, seen: frozenset) -> tuple[str, ...] | None:
        key = (id(scope), identifier_key(name))
        if key in seen or scope.outer_columns or not isinstance(scope.expression, exp.Select):
            return None
        select = scope.expression
        group = select.args.get('group')
        if group and any(group.args.get(key) for key in ('rollup', 'cube', 'grouping_sets')):
            return None
        selected_sources = list(scope.selected_sources.values())
        if len({id(source) for _, source in selected_sources}) != len(selected_sources):
            return None
        if any(table.args.get('pivots') for table, _ in selected_sources):
            return None
        candidates = []
        for item in select.expressions:
            output = item.args.get('alias') if isinstance(item, exp.Alias) else item.this if isinstance(item, exp.Column) else None
            if isinstance(output, exp.Identifier) and identifier_key(output) == key[1]:
                candidates.append(item.this if isinstance(item, exp.Alias) else item)
            elif isinstance(item, exp.Star) and not any(item.args.values()):
                candidates.append(exp.Column(this=name.copy()))
            elif isinstance(item, exp.Column) and item.is_star and not any(item.this.args.values()):
                candidates.append(exp.Column(this=name.copy(), table=item.args.get('table').copy()))
        if len(candidates) != 1 or not isinstance(candidates[0], exp.Column):
            return None
        column = candidates[0]
        if column.db or column.catalog:
            return None
        sources = list(scope.selected_sources.items())
        if column.table:
            qualifier = column.args['table']
            sources = [(alias, pair) for alias, pair in sources
                       if identifier_key(pair[0].args['alias'].this if pair[0].args.get('alias')
                                         else pair[0].this) == identifier_key(qualifier)]
        if len(sources) != 1:
            return None
        table, source = sources[0][1]
        joins = select.args.get('joins') or []
        if joins:
            # Null-extension can change even a syntactically direct column.
            # Only follow the preserved first source through LEFT/INNER joins.
            first_source = next(iter(scope.selected_sources.values()))
            if sources[0][1] != first_source or any(str(join.args.get('side') or '').upper() not in {'', 'LEFT'} for join in joins):
                return None
        if isinstance(source, Scope):
            # CTE column lists rename outputs by position; require explicit support.
            if source.outer_columns:
                return None
            return resolve(source, column.this, seen | {key})
        if not isinstance(source, exp.Table) or not source.catalog or not source.db:
            return None
        return tuple(identifier_key(part) for part in source.parts) + (identifier_key(column.this),)

    result: dict[tuple[str, ...], list[str]] = {}
    if root is None:
        return result
    for output in outputs:
        name = str(output.get('name') or output.get('column_name') or '')
        if not name:
            continue
        try:
            # Metadata names without explicit quotes are unquoted SQL names.
            identifier = parse_one(name, read='snowflake')
            if not isinstance(identifier, exp.Column) or identifier.table:
                continue
            # Metadata can carry exact Snowflake names without SQL quote marks.
            # Resolve both forms, accepting only one distinct SQL output identity.
            identifiers = [identifier.this]
            if not identifier.this.args.get('quoted') and name != name.upper():
                identifiers.append(exp.to_identifier(name, quoted=True))
            matches = [(candidate, resolve(root, candidate, frozenset())) for candidate in identifiers]
            matches = [(candidate, physical) for candidate, physical in matches if physical]
            if len(matches) == 1:
                candidate, physical = matches[0]
                result.setdefault(physical, []).append(candidate.sql(dialect='snowflake'))
        except Exception:
            continue
    return result
