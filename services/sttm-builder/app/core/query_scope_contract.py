"""Scope-owned SQL facts shared by upload and visual synchronization.

SQL bodies are authoritative. Structured fields describe the same AST and do
not substitute a subset of equality keys for an ON predicate.
"""
from __future__ import annotations

import hashlib
from typing import Any

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot import parse, parse_one


def bind_existing_cte_definitions(document: dict[str, Any], descriptors: list[dict[str, Any]], sql: str) -> None:
    """Reuse only outer definitions with an exact, complete structural SQL proof."""
    roots = {scope["scope_id"] for scope in document.get("query_scopes", []) if not scope.get("parent_scope_id")}

    def identifier_key(value: str) -> str:
        identifier = parse_one(value, into=exp.Identifier, read="snowflake")
        return identifier.name if identifier.args.get("quoted") else identifier.name.upper()

    def tree(value: str) -> str:
        return normalize_identifiers(parse_one(value, read="snowflake"), dialect="snowflake").sql(
            dialect="snowflake", comments=False,
        )

    statements = [statement for statement in parse(sql, read="snowflake") if isinstance(statement, exp.Query)]
    outer_with = statements[-1].args.get("with_") if statements else None
    renamed_outputs = {identifier_key(cte.args["alias"].this.sql(dialect="snowflake"))
                       for cte in outer_with.expressions if cte.args["alias"].args.get("columns")} if outer_with else set()
    for cte in document.get("ctes", []):
        scope = cte.get("scope_contract") or {}
        if scope.get("parent_scope_id") not in roots or identifier_key(scope.get("name_sql") or cte["name"]) in renamed_outputs:
            continue
        matches = []
        for source in descriptors:
            if source.get("definition_relation_id") or not source.get("sql_text"):
                continue
            try:
                name = identifier_key(scope.get("name_sql") or cte["name"])
                aliases = [source.get("alias")]
                if source.get("query_scope") and source.get("definition_sql"):
                    aliases.append(source.get("original_cte_name"))
                if not any(value and identifier_key(value) == name for value in aliases):
                    continue
                previous = tree(source["sql_text"])
                if any(value and tree(value) == previous for value in (cte.get("definition_sql"), cte.get("sql_text"))):
                    matches.append(source)
            except (ValueError, TypeError, KeyError, SqlglotError):
                continue
        if len(matches) == 1:
            cte["existing_relation_id"] = matches[0].get("relation_id") or matches[0].get("id")


def _sql(node: exp.Expression | None) -> str | None:
    return node.sql(dialect="snowflake") if isinstance(node, exp.Expression) else None


def _column_reference(column: exp.Column) -> dict[str, Any]:
    return {
        "qualifier": column.table,
        "name": column.name,
        "name_sql": _sql(column.this),
        "sql": _sql(column),
        "quoted": bool(column.this.args.get("quoted")),
        "qualifier_quoted": bool(column.args.get("table") and column.args["table"].args.get("quoted")),
    }


def _structured_join(predicate: exp.Expression | None, relations: list[dict[str, Any]], right_id: str | None) -> dict[str, Any] | None:
    """Convert the complete ON tree, never a subset of its equality keys."""
    operators = {exp.EQ: "=", exp.NEQ: "!=", exp.LT: "<", exp.LTE: "<=", exp.GT: ">", exp.GTE: ">="}
    reverse = {"=": "=", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}

    def unwrap(node: exp.Expression) -> exp.Expression:
        while isinstance(node, exp.Paren):
            node = node.this
        return node

    def resolve(node: exp.Expression) -> tuple[str, str] | None:
        if not isinstance(node, exp.Column) or not node.table or node.db or node.catalog or node.is_star:
            return None
        quoted = bool(node.args["table"].args.get("quoted"))
        key = node.table if quoted else node.table.upper()
        matches = [relation for relation in relations if (
            relation["alias"] if relation["alias_quoted"] else relation["alias"].upper()
        ) == key]
        if len(matches) != 1:
            return None
        return matches[0]["relation_instance_id"], _sql(node.this) if node.this.args.get("quoted") else node.name

    if predicate is None or not right_id:
        return None
    pending = [predicate]
    pairs: list[dict[str, str]] = []
    left_ids: set[str] = set()
    while pending:
        node = unwrap(pending.pop())
        if isinstance(node, exp.And):
            pending.extend([node.expression, node.this])
            continue
        operator = operators.get(type(node))
        if not operator:
            return None
        left, right = resolve(unwrap(node.this)), resolve(unwrap(node.expression))
        if not left or not right or left[0] == right[0]:
            return None
        if left[0] == right_id:
            left, right, operator = right, left, reverse[operator]
        if right[0] != right_id:
            return None
        left_ids.add(left[0])
        pairs.append({"left_column": left[1], "operator": operator, "right_column": right[1]})
    if len(left_ids) != 1 or not pairs:
        return None
    return {"left_relation_id": next(iter(left_ids)), "right_relation_id": right_id, "conditions": pairs}


def _output_contract(item: exp.Expression, ordinal: int) -> dict[str, Any]:
    inner = item.this if isinstance(item, exp.Alias) else item
    return {
        "name": item.alias_or_name,
        "sql": _sql(item),
        "ordinal": ordinal,
        "direct_column": _column_reference(inner) if isinstance(inner, exp.Column) and not inner.is_star else None,
        "star": isinstance(inner, exp.Star) or isinstance(inner, exp.Column) and inner.is_star,
        "star_qualifier": inner.table if isinstance(inner, exp.Column) and inner.is_star else None,
        "plain_star": (isinstance(inner, exp.Star) and not any(inner.args.values()))
        or (isinstance(inner, exp.Column) and inner.is_star and not any(inner.this.args.values())),
        "source_columns": [_column_reference(column) for column in inner.find_all(exp.Column) if not column.is_star],
    }


def replace_scope_definition(sql: str, scope_id: str, definition_sql: str, expected_definition_hash: str | None = None) -> str:
    query = parse_one(sql, read="snowflake")
    replacement = parse_one(definition_sql, read="snowflake")
    scopes = list(traverse_scope(query))
    matching = [scope for index, scope in enumerate(scopes) if f"statement:0/scope:{index}" == scope_id]
    if len(matching) != 1 or not isinstance(replacement, exp.Query):
        raise ValueError("The edited query scope is no longer available. Apply SQL again before saving.")
    original = matching[0].expression
    if expected_definition_hash and hashlib.sha256(str(_sql(original)).encode("utf-8")).hexdigest() != expected_definition_hash:
        raise ValueError("The edited query scope changed. Apply SQL again before saving.")
    if original is query:
        return replacement.sql(dialect="snowflake", pretty=True)
    original.replace(replacement)
    return query.sql(dialect="snowflake", pretty=True)


def editable_scope_contract(sql: str, source_name: str) -> dict[str, Any]:
    """Derive saved editor metadata from SQL, never from stale client metadata."""
    scopes = query_scope_contract(parse_one(sql, read="snowflake"), "statement:0")["scopes"]
    root = next((scope for scope in scopes if scope["parent_scope_id"] is None), None)
    if root is None:
        raise ValueError("No query scope is available in this SQL.")
    relations = root["relations"]
    if (len(relations) == 1 and root["projection_sql"] == "*" and not root["joins"]
            and not any(value for key, value in root["clauses"].items() if key != "with_")):
        owned = next((scope for scope in scopes if scope["scope_id"] == relations[0]["source_scope_id"]
                      and scope["kind"] == "cte" and scope["name"] == source_name), None)
        if owned is not None:
            return owned
    return root


def query_scope_contract(query: exp.Expression, statement_id: str) -> dict[str, Any]:
    # SQLGlot's scope lookup is case-sensitive. Bind on a Snowflake-normalized
    # copy, but emit every SQL fragment and identifier from the untouched AST.
    binding_query = query.copy()
    original_nodes = {id(copied): original for original, copied in zip(query.walk(), binding_query.walk())}
    binding_nodes = {id(original): copied for original, copied in zip(query.walk(), binding_query.walk())}
    normalize_identifiers(binding_query, dialect="snowflake")
    scopes = list(traverse_scope(binding_query))
    scope_ids = {id(scope): f"{statement_id}/scope:{index}" for index, scope in enumerate(scopes)}
    scope_by_expression = {id(original_nodes[id(scope.expression)]): scope for scope in scopes}
    records: list[dict[str, Any]] = []
    for scope in scopes:
        scope_id = scope_ids[id(scope)]
        expression = original_nodes[id(scope.expression)]
        cte = expression.parent if isinstance(expression.parent, exp.CTE) else None
        relations: list[dict[str, Any]] = []
        from_clause = expression.args.get("from_")
        owned_relations = ([from_clause.this] if from_clause is not None else []) + [
            join.this for join in expression.args.get("joins") or []
        ]
        ast_relations = {binding_nodes[id(relation)].alias_or_name: relation for relation in owned_relations}
        positions = {id(relation): ordinal for ordinal, relation in enumerate(owned_relations)}
        relation_positions: dict[str, int] = {}
        for index, (binding_alias, (binding_node, source)) in enumerate(scope.selected_sources.items()):
            node = original_nodes[id(binding_node)]
            physical = original_nodes[id(source)] if isinstance(source, exp.Table) else None
            source_expression = original_nodes[id(source.expression)] if isinstance(source, Scope) else None
            source_node = ast_relations.get(binding_alias, node)
            alias = source_node.alias_or_name
            instance_id = f"{scope_id}/relation:{index}"
            relation_positions[instance_id] = positions.get(id(source_node), len(positions))
            relations.append({
                "relation_instance_id": instance_id,
                "alias": alias,
                "alias_quoted": bool((source_node.args.get("alias").this if source_node.args.get("alias") else node.this if isinstance(node, exp.Table) else exp.Identifier()).args.get("quoted")),
                "alias_sql": _sql(source_node.args.get("alias").this) if source_node.args.get("alias") else _sql(node.this) if isinstance(node, exp.Table) else alias,
                "relation_name": (
                    ".".join(part.sql(dialect="snowflake") for part in physical.parts) if physical is not None
                    else source_expression.parent.alias_or_name if source_expression is not None and isinstance(source_expression.parent, exp.CTE)
                    else alias
                ),
                "source_scope_id": scope_ids.get(id(source)) if isinstance(source, Scope) else None,
                "sql": _sql(source_node),
                "identifier_parts": [
                    {"name": part.name, "quoted": bool(part.args.get("quoted"))}
                    for part in physical.parts
                ] if physical is not None else [],
            })
        relations.sort(key=lambda relation: relation_positions[relation["relation_instance_id"]])
        aliases = {item["alias"] if item["alias_quoted"] else item["alias"].upper(): item["relation_instance_id"] for item in relations}
        def alias_key(identifier: exp.Expression | None) -> str | None:
            return binding_nodes[id(identifier)].name if identifier is not None else None
        joins = []
        for index, join in enumerate(expression.args.get("joins") or []):
            predicate = join.args.get("on")
            right_id = aliases.get(binding_nodes[id(join.this)].alias_or_name)
            joins.append({
                "join_id": f"{scope_id}/join:{index}",
                "scope_id": scope_id,
                "right_relation_id": right_id,
                "referenced_relation_ids": sorted({
                    aliases[alias_key(column.args.get("table"))] for column in predicate.find_all(exp.Column)
                    if alias_key(column.args.get("table")) in aliases
                }) if predicate is not None else [],
                "join_type": " ".join(str(join.args.get(key) or "") for key in ("side", "kind")).strip() or "INNER",
                "predicate": _sql(join.args.get("on")),
                "structured": _structured_join(predicate, relations[:index + 2], right_id),
                "using": [_sql(item) for item in join.args.get("using") or []],
                "sql": _sql(join),
            })
        clauses = {key: _sql(expression.args.get(key)) for key in (
            "where", "group", "having", "qualify", "order", "limit", "offset", "distinct", "with_",
        )}
        if expression.args.get("windows"):
            clauses["windows"] = "WINDOW " + ", ".join(_sql(window) for window in expression.args["windows"])
        records.append({
            "scope_id": scope_id,
            "parent_scope_id": scope_ids.get(id(scope.parent)) if scope.parent else None,
            "kind": "cte" if cte is not None else "query",
            "query_kind": expression.key,
            "set_operation_distinct": expression.args.get("distinct") if isinstance(expression, exp.SetOperation) else None,
            "name": cte.alias_or_name if cte is not None else None,
            "name_sql": _sql(cte.args["alias"].this) if cte is not None else None,
            "definition_sql": _sql(expression),
            "definition_hash": hashlib.sha256(str(_sql(expression)).encode("utf-8")).hexdigest(),
            "relations": relations,
            "joins": joins,
            "clauses": clauses,
            "outputs": [_output_contract(item, index) for index, item in enumerate(expression.expressions)],
            "projection_sql": ", ".join(item.sql(dialect="snowflake") for item in expression.expressions),
            "referenced_columns": [_column_reference(original_nodes[id(column)]) for column in scope.columns if not column.is_star],
            "dependency_scope_ids": sorted({item["source_scope_id"] for item in relations if item["source_scope_id"]}),
        })

    ctes: dict[int, dict[str, Any]] = {}
    for cte in query.find_all(exp.CTE):
        scope = scope_by_expression.get(id(cte.this))
        if scope is None:
            continue
        # CTEs declared within this definition already reside in its body. Only
        # lexical predecessors referenced by its subtree belong in the wrapper.
        internal = {id(node) for node in cte.this.walk()}
        needed: dict[int, exp.CTE] = {}
        visiting: set[int] = set()
        diagnostics: list[str] = []
        if isinstance(cte.parent, exp.With) and cte.parent.args.get("recursive"):
            # Recursive scopes can point at the anchor branch rather than the
            # owning CTE in SQLGlot. Do not emit a non-recursive wrapper for it.
            diagnostics.append("recursive_dependency")

        def visit(current: Scope) -> None:
            if id(current) in visiting:
                diagnostics.append("recursive_dependency")
                return
            visiting.add(id(current))
            for child in current.traverse():
                for _, source in child.selected_sources.values():
                    if not isinstance(source, Scope):
                        continue
                    owner = original_nodes[id(source.expression)].parent
                    if not isinstance(owner, exp.CTE) or id(owner) in internal:
                        continue
                    if owner is cte:
                        diagnostics.append("recursive_dependency")
                        continue
                    if id(owner) not in needed:
                        visit(source)
                        needed[id(owner)] = owner
            visiting.remove(id(current))

        visit(scope)
        dependency_nodes = list(needed.values())
        names = [item.alias_or_name for item in dependency_nodes]
        if len(names) != len(set(names)):
            diagnostics.append("shadowed_dependency_names")
        wrapper = exp.select("*").from_(exp.Table(this=cte.args["alias"].this.copy()))
        wrapper.set("with_", exp.With(expressions=[item.copy() for item in [*dependency_nodes, cte]]))
        record = next(item for item in records if item["scope_id"] == scope_ids[id(scope)])
        ctes[id(cte)] = {
            **record,
            "executable_sql": _sql(wrapper) if not diagnostics else None,
            "dependency_names": names,
            "diagnostics": sorted(set(diagnostics)),
        }
    return {"version": "1", "scopes": records, "ctes_by_node": ctes}