"""Bind uploaded CTE definitions by SQL scope, independent of incoming hashes."""
from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, build_scope

from app.core.automap_deterministic import _equivalent, _identifier, _key, _one, _parts, _query_output_identifiers
from app.core.automap_retrieval import digest
from app.core.sql_parser import AuthoredSqlPreparationError, _inline_declared_variables, prepare_authored_mapping_sql


def _scoped(sql):
    tree = normalize_identifiers(_one(sql), dialect="snowflake")
    root = build_scope(tree)
    if root is None:
        raise ValueError("Selected CTE has no query scope")
    with_clause = tree.args.get("with") or tree.args.get("with_")
    scopes = {id(scope.expression): scope for scope in root.traverse()}
    definitions = {}
    for cte in with_clause.expressions if with_clause else []:
        name = _key(cte.args["alias"].this)
        if name in definitions:
            raise ValueError("Selected CTE has ambiguous definitions")
        definitions[name] = scopes[id(cte.this)]
    return tree, root, definitions


def _wrapper(tree):
    """Only a plain full-output SELECT is a wrapper; filters are definitions."""
    if not isinstance(tree, exp.Select) or len(tree.expressions) != 1:
        return None
    if not isinstance(tree.expressions[0], exp.Star) or any(tree.expressions[0].args.values()):
        return None
    permitted = {"expressions", "from", "from_", "with", "with_"}
    if any(value for key, value in tree.args.items() if key not in permitted):
        return None
    source = tree.args.get("from") or tree.args.get("from_")
    table = source.this if source else None
    if not isinstance(table, exp.Table) or table.db or table.catalog:
        return None
    # A table expression can change rows (SAMPLE, time travel, pivots) or
    # outputs (positional aliases) even when its SELECT has no modifiers.
    if any(value for key, value in source.args.items() if key != "this"):
        return None
    if any(value for key, value in table.args.items() if key not in {"this", "alias"}):
        return None
    alias = table.args.get("alias")
    if alias is not None and any(value for key, value in alias.args.items() if key != "this"):
        return None
    return table


def _reachable(scope):
    pending, seen, result = [scope], set(), []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        result.append(current)
        pending.extend(source for _table, source in current.selected_sources.values() if isinstance(source, Scope))
        pending.extend(current.subquery_scopes + current.union_scopes + current.table_scopes)
    return result


def _require_supported(scope):
    for current in _reachable(scope):
        owner = current.expression.parent
        if isinstance(owner, exp.CTE) and owner.args["alias"].args.get("columns"):
            raise ValueError("Selected CTE dependency has unsupported positional output aliases")


_BINDING_NODE = "automap_binding_node"


def _binding_manifest(root, active):
    """Fingerprint source identities by stable AST location, never SQL names alone."""
    bindings = {}
    for scope in root.traverse():
        owner = scope.expression.meta[_BINDING_NODE]
        if owner not in active:
            continue
        for alias, (_table, source) in scope.selected_sources.items():
            identity = (("scope", source.expression.meta[_BINDING_NODE]) if isinstance(source, Scope)
                        else ("physical", source.sql(dialect="snowflake")))
            bindings[(owner, alias)] = identity
    return bindings


def _verify_rebinding(root, aliases, active, before):
    # The compiler emits graph CTEs under their runtime names. Rebuild that
    # namespace on a copy; retaining old Scope objects would hide name capture.
    tree = root.expression.copy()
    with_clause = tree.args.get("with") or tree.args.get("with_")
    retained = []
    for cte in with_clause.expressions:
        name = _key(cte.args["alias"].this)
        if name in aliases:
            cte.args["alias"].set("this", _identifier(aliases[name]))
            retained.append(cte)
    with_clause.set("expressions", retained)
    rebound = build_scope(normalize_identifiers(tree, dialect="snowflake"))
    if rebound is None or _binding_manifest(rebound, active) != before:
        raise ValueError("CTE runtime rewrite changes relation bindings")


def _rebind(root, definitions, aliases, *, roots=None):
    """Prove that runtime names cannot capture or redirect authored bindings."""
    identities = {id(scope): name for name, scope in definitions.items()}
    runtime_names = {_key(_identifier(alias)) for alias in aliases.values()}
    if len(runtime_names) != len(aliases):
        raise ValueError("CTE runtime aliases are ambiguous")
    # Only emitted definitions and their reachable scopes participate. Unused
    # authored CTEs are not new graph dependencies or reasons to block a source.
    active_scopes = {id(scope): scope for name in (aliases if roots is None else roots)
                     for scope in _reachable(definitions[name])}
    for index, node in enumerate(root.expression.walk()):
        node.meta[_BINDING_NODE] = index
    active = {scope.expression.meta[_BINDING_NODE] for scope in active_scopes.values()}
    before = _binding_manifest(root, active)
    edits = []
    changed_names = {_key(_identifier(alias)) for name, alias in aliases.items()
                     if _key(_identifier(alias)) != name}
    for scope in active_scopes.values():
        for table, source in scope.selected_sources.values():
            name = identities.get(id(source)) if isinstance(source, Scope) else None
            if name is not None and name not in aliases:
                raise ValueError("Selected CTE dependency has no graph runtime binding")
            if (isinstance(source, exp.Table) and not source.db and not source.catalog
                    and isinstance(source.this, exp.Identifier) and _key(source.this) in changed_names):
                raise ValueError("CTE runtime alias collides with a physical source binding")
            if name not in aliases or not isinstance(table, exp.Table) or _key(_identifier(aliases[name])) == name:
                continue
            runtime_name = _key(_identifier(aliases[name]))
            captured = scope.cte_sources.get(runtime_name)
            if captured is not None and id(captured) not in identities:
                raise ValueError("CTE runtime alias collides with a nested CTE binding")
            edits.append((table, aliases[name]))
    for table, alias in edits:
        # FROM p becomes FROM runtime_p AS p. Explicit aliases and their
        # bound column references remain intact, including quoted names.
        if not table.args.get("alias"):
            table.set("alias", exp.TableAlias(this=table.this.copy()))
        table.set("this", _identifier(alias))
    _verify_rebinding(root, aliases, active, before)


_REUSED_CTE_UNAVAILABLE = (
    "Auto-map could not verify the reused CTE {name}: it has no saved definition or view. "
    "Open the CTE in Select Tables, validate it, and retry."
)
_REUSED_CTE_DEPENDENCIES = (
    "Auto-map cannot verify the reused CTE {name} because it depends on other CTEs and this "
    "mapping has no uploaded SQL script. Add the dependent CTEs to this mapping or map it from "
    "its SQL upload."
)


def _hydrate_reused_ctes(req, named):
    """Verify CTEs reused by a mapping that carries no authored script.

    Manual mappings may select CTEs saved by an earlier SQL upload. Each one is
    proved against its own saved definition, which hydration never rewrites, so
    a repeated pass sees the same authored SQL. A saved view needs no SQL proof.
    """
    graph, workspace = req.context.relation_graph, req.context.workspace_context
    named_ids = {node.relation_id for node in named}
    hydrated = {}
    for node in named:
        if node.definition_relation_id:
            continue  # A shared occurrence is proved through its definition node.
        scope = node.query_scope or {}
        definition = (node.definition_sql or scope.get("definition_sql") or "").strip().rstrip(";").strip()
        if not definition:
            if node.physical_view_name:
                continue
            raise AuthoredSqlPreparationError("authored_cte_contract",
                                              _REUSED_CTE_UNAVAILABLE.format(name=node.original_cte_name))
        # An inline subquery is part of this definition; a named scope reference is another CTE.
        relations = scope.get("relations")
        named_dependencies = [relation for relation in relations or []
                              if relation.get("source_scope_id")
                              and not str(relation.get("sql") or "").lstrip().startswith("(")]
        if node.parent_relation_ids or named_dependencies or (scope.get("dependency_scope_ids") and not relations):
            raise AuthoredSqlPreparationError("authored_cte_contract",
                                              _REUSED_CTE_DEPENDENCIES.format(name=node.original_cte_name))
        name = _identifier(node.original_cte_name).sql(dialect="snowflake")
        authored = f"WITH {name} AS (\n{definition}\n) SELECT * FROM {name}"
        single = req.model_copy(update={"context": req.context.model_copy(update={
            "relation_graph": graph.model_copy(update={
                "nodes": [item for item in graph.nodes
                          if item.relation_id not in named_ids or item.relation_id == node.relation_id]}),
            "workspace_context": workspace.model_copy(update={"mapping_sql": authored, "raw_mapping_sql": None}),
        })})
        result = hydrate_authored_cte_graph(single)
        hydrated[node.relation_id] = next(item for item in result.context.relation_graph.nodes
                                          if item.relation_id == node.relation_id)
    if not hydrated:
        return req
    return req.model_copy(update={"context": req.context.model_copy(update={
        "relation_graph": graph.model_copy(update={
            "nodes": [hydrated.get(node.relation_id, node) for node in graph.nodes]})})})


def hydrate_authored_cte_graph(req):
    graph, workspace = req.context.relation_graph, req.context.workspace_context
    if workspace is None:
        return req
    nodes = graph.nodes if graph else []
    named = [node for node in nodes if node.kind.value == "DERIVED_SOURCE" and node.original_cte_name]
    sql = workspace.mapping_sql or workspace.raw_mapping_sql
    if not sql:
        if named:
            return _hydrate_reused_ctes(req, named)
        return req
    value_names = {binding.value[1:].upper() for binding in (graph.value_bindings if graph else [])
                   if binding.value and binding.value.startswith("$")}
    prepared_sql, declared_bindings = prepare_authored_mapping_sql(sql, project_value_names=value_names)
    if not named:
        return req
    if workspace.mapping_sql and workspace.raw_mapping_sql and workspace.mapping_sql != workspace.raw_mapping_sql:
        raise ValueError("Current authored SQL conflicts with the CTE graph")
    statement = _one(prepared_sql)
    if isinstance(statement, exp.Insert):
        destination = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
        target = workspace.target_table
        if not isinstance(destination, exp.Table) or not target or tuple(_key(part) for part in destination.parts) != _parts(target.qualified_name):
            raise AuthoredSqlPreparationError("sql_script_target", "The INSERT destination must match the selected target table.")
        prepared_sql = statement.expression.sql(dialect="snowflake")
    _tree, root, definitions = _scoped(prepared_sql)

    def matches_authored_body(actual, expected):
        if _equivalent(actual, expected):
            return True
        # Older import snapshots materialized SET defaults in CTEs. Prove that
        # exact legacy shape, then hydrate with the current project placeholders.
        if not declared_bindings:
            return False
        bound = _inline_declared_variables(expected.sql(dialect="snowflake"), declared_bindings)
        return _equivalent(actual, _one(bound))
    aliases = {_key(_identifier(node.original_cte_name)): node.alias for node in named}
    if len(aliases) != len(named):
        raise ValueError("Selected CTE names are ambiguous")
    if not set(aliases) <= definitions.keys():
        raise ValueError("A selected CTE is missing from the current authored SQL")
    selected_names = set(aliases)
    identities = {id(scope): name for name, scope in definitions.items()}
    private_dependencies = {}
    for name in selected_names:
        _require_supported(definitions[name])
        private_dependencies[name] = {
            identities[id(scope)] for scope in _reachable(definitions[name])
            if id(scope) in identities and identities[id(scope)] not in selected_names
        }
    private = set().union(*private_dependencies.values())
    declared = {
        _key(_identifier((getattr(item, "query_scope", None) or {}).get("name_sql") or item.name))
        for item in workspace.derived_sources
        if not item.is_selected and item.name and item.id.startswith("sql-cte:")
    }
    if not private <= declared:
        raise ValueError("Selected CTE dependency has no graph runtime binding")
    raw_statement = _one(prepared_sql)
    raw_with = raw_statement.args.get("with") or raw_statement.args.get("with_")
    raw_ctes = {_key(cte.args["alias"].this): cte for cte in raw_with.expressions}
    aliases.update({name: raw_ctes[name].args["alias"].this.sql(dialect="snowflake") for name in private})

    # Capture the authored dependency bodies before changing their table names.
    original_bodies = {name: scope.expression.copy() for name, scope in definitions.items()}
    emitted_bodies = selected_names - {name for name, dependencies in private_dependencies.items() if dependencies}
    if emitted_bodies:
        _rebind(root, definitions, aliases, roots=emitted_bodies)
    updated = []
    for node in graph.nodes:
        if node not in named:
            updated.append(node)
            continue
        name = _key(_identifier(node.original_cte_name))
        expected = definitions[name].expression
        original_body = original_bodies[name]
        from app.core.automap_output_identifiers import bind_output_columns
        # A single physical SELECT * is a deferred catalog contract. It adds no
        # output claims here; the normal derived-output check verifies them.
        projections = original_body.expressions
        wildcard = (
            isinstance(original_body, exp.Select) and len(projections) == 1
            and isinstance(projections[0], exp.Star) and not any(projections[0].args.values())
            and len(definitions[name].selected_sources) == 1
            and isinstance(next(iter(definitions[name].selected_sources.values()))[1], exp.Table)
        )
        if wildcard:
            output_columns = node.output_columns
        else:
            identifiers = _query_output_identifiers(original_body)
            if not node.output_columns:
                raise ValueError("Selected CTE outputs differ from current authored SQL")
            output_columns = bind_output_columns(node.output_columns, identifiers)
        actual_tree, actual_root, actual_defs = _scoped(node.sql_text or "")
        wrapper = _wrapper(actual_tree)
        if wrapper is not None:
            source_name = _key(wrapper.this)
            if source_name != name:
                raise ValueError("Selected CTE wrapper refers to a different definition")
            if actual_defs:
                selected = actual_root.selected_sources.get(wrapper.alias_or_name)
                actual_scope = selected[1] if selected else None
                if not isinstance(actual_scope, Scope) or actual_scope is not actual_defs.get(name):
                    raise ValueError("Selected CTE wrapper is not bound to its definition")
                _require_supported(actual_scope)
                relevant = {id(scope) for scope in _reachable(actual_scope)}
                if not private_dependencies[name] <= {key for key, scope in actual_defs.items() if id(scope) in relevant}:
                    raise ValueError("A selected CTE must include its saved private definitions")
                for dependency, scope in actual_defs.items():
                    if id(scope) in relevant and (dependency not in original_bodies
                            or not matches_authored_body(scope.expression, original_bodies[dependency])):
                        raise ValueError("Selected CTE body or dependency differs from current authored SQL")
            # A bare frontend name wrapper resolves only in this authored scope.
        elif not (matches_authored_body(actual_tree, expected) or matches_authored_body(actual_tree, original_body)):
            # Hashes are never a substitute for this comparison of actual SQL.
            raise ValueError("Selected CTE body differs from the current authored SQL")
        if private_dependencies[name]:
            if not actual_defs:
                raise ValueError("A selected CTE must include its saved private definitions")
            closure = {identities[id(scope)] for scope in _reachable(definitions[name]) if id(scope) in identities}
            # Keep these dependencies lexical. They are part of the selected
            # CTE's population, not sources that Auto-map may join directly.
            wrapper = exp.select("*").from_(exp.Table(this=raw_ctes[name].args["alias"].this.copy()))
            wrapper.set("with_", exp.With(expressions=[cte.copy() for key, cte in raw_ctes.items() if key in closure]))
            body_sql = wrapper.sql(dialect="snowflake")
        else:
            body_sql = expected.sql(dialect="snowflake")
        current_hash = digest({"sql": body_sql, "parents": node.parent_relation_ids,
                               "authored_sql": digest(sql)})
        updated.append(node.model_copy(update={"sql_text": body_sql, "dependency_hash": current_hash, "output_columns": output_columns}))
    return req.model_copy(update={"context": req.context.model_copy(update={
        "relation_graph": graph.model_copy(update={"nodes": updated})})})
