"""Project physical join predicates only through unambiguous SQL passthroughs."""
from __future__ import annotations

import hashlib
from sqlglot import exp, parse

from sqlglot.errors import ParseError


def passthrough(sql: str):
    """Conservative supported shape: one fully qualified table, explicit columns.

    WHERE stays inside the derived relation; it is not lifted into the join.
    Joins, aggregation, DISTINCT, windows, CTEs and computed outputs are rejected.
    """
    try:
        statements = parse(sql, read="snowflake")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            return None
        query = statements[0]
        if any(query.args.get(key) for key in ("joins", "group", "having", "qualify", "distinct", "limit", "offset", "with_", "with")):
            return None
        tables = list(query.find_all(exp.Table))
        if len(tables) != 1 or any(query.find_all(exp.Subquery)):
            return None
        table = tables[0]
        if len(table.parts) != 3:
            return None
        def identity(item):
            return item.name if item.args.get("quoted") else item.name.upper()
        base = tuple(identity(part) for part in table.parts)
        alias_node = table.args.get("alias")
        alias_identifier = alias_node.this if alias_node is not None else table.this
        alias = identity(alias_identifier)
        outputs = {}
        names = set()
        for projection in query.expressions:
            column = projection.this if isinstance(projection, exp.Alias) else projection
            if not isinstance(column, exp.Column) or column.is_star:
                return None
            if column.table and identity(column.args["table"]) != alias:
                return None
            if column.db and (identity(column.args["db"]) != base[1] or
                              column.catalog and identity(column.args["catalog"]) != base[0]):
                return None
            output = identity(projection.args["alias"]) if isinstance(projection, exp.Alias) else identity(column.this)
            source = identity(column.this)
            if output in names or source in outputs:
                return None
            names.add(output)
            outputs[source] = output
        return base, outputs
    except (ValueError, TypeError, ParseError):
        return None


def project_derived_relationships(relationships, derived_sources):
    result = []
    for derived in derived_sources:
        resolved = passthrough(derived.sql)
        if resolved is None:
            continue
        base, outputs = resolved
        for relationship in relationships:
            left = tuple(getattr(relationship.left_table, key) for key in ("database", "schema", "table"))
            right = tuple(getattr(relationship.right_table, key) for key in ("database", "schema", "table"))
            if (left == base) == (right == base) or not relationship.conditions:
                continue
            side = "left" if left == base else "right"
            # Outer joins with the derived relation on the nullable side can
            # change population after filtering. Offer only safe orientation.
            if relationship.join_type.upper() not in ({"INNER", "LEFT"} if side == "left" else {"INNER", "RIGHT"}):
                continue
            conditions = []
            for condition in relationship.conditions:
                source = getattr(condition, side + "_column")
                if source not in outputs:
                    break
                conditions.append(condition.model_copy(update={side + "_column": outputs[source]}))
            if len(conditions) != len(relationship.conditions):
                continue
            token = hashlib.sha256((relationship.id + derived.id + derived.sql).encode()).hexdigest()[:24]
            result.append(relationship.model_copy(update={
                "id": "derived_join_" + token, side + "_relation_id": derived.id,
                "conditions": conditions, "locked": False, "review_required": True,
                "review_reason": "Exact SQL passthrough projection; review population and cardinality before accepting",
                "evidence": {**(relationship.evidence or {}), "physical_relationship_id": relationship.id,
                             "derived_source_id": derived.id, "definition_hash": hashlib.sha256(derived.sql.encode()).hexdigest(),
                             "projection_kind": "single_table_passthrough"},
            }))
    return result
