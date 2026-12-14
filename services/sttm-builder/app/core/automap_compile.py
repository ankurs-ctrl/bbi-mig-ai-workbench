"""Compile Auto-map proposals against the prepared graph and current Values."""
from app.core.automap_retrieval import digest

class ProposalError(ValueError):
    pass

def compile_request(snap, mappings, *, explain=False):
    from app.schema.mapping_sql import MappingSqlCompileRequest
    from app.schema.sttm_builder import RelationGraphContext

    graph = RelationGraphContext.model_validate(snap["relation_graph"])
    constraints = snap["constraints"]
    modifiers = constraints.get("source_query_modifiers") or {}
    graph_modifiers = {
        key: value
        for key, value in modifiers.items()
        if key in {"having", "qualify", "distinct", "limit", "offset"}
    }
    if (
        graph.query_modifiers
        and graph_modifiers
        and graph.query_modifiers != graph_modifiers
    ):
        raise ProposalError("source_population_modifier_conflict")
    graph = graph.model_copy(
        update={"query_modifiers": graph_modifiers or graph.query_modifiers}
    )
    from sqlglot import parse_one, exp

    # The shared compiler represents these clauses explicitly. Unsupported
    # shape-changing modifiers must fail before any proposal/data query.
    supported = {
        "where_predicates",
        "group_by_expressions",
        "qualify_predicates",
        "order_by_expressions",
        "having",
        "qualify",
        "distinct",
        "limit",
        "offset",
    }
    if any(
        value not in (None, False, [], {})
        for key, value in modifiers.items()
        if key not in supported
    ):
        raise ProposalError("source_population_modifier_not_supported")

    def clause(name, kind):
        sql = constraints.get(name)
        if not sql:
            return []
        tree = parse_one(
            "SELECT 1 " + ("GROUP BY " if kind == "group" else "ORDER BY ") + sql,
            read="snowflake",
        )
        return [item.sql(dialect="snowflake") for item in tree.args[kind].expressions]

    groups = (
        clause("source_group_by_sql", "group")
        or modifiers.get("group_by_expressions")
        or []
    )
    orders = (
        clause("source_order_by_sql", "order")
        or modifiers.get("order_by_expressions")
        or []
    )
    where = []
    if constraints.get("source_filter_sql"):
        where.append(constraints["source_filter_sql"])
    where.extend(modifiers.get("where_predicates") or [])
    return MappingSqlCompileRequest(
        relation_graph=graph,
        mappings=mappings,
        driving_relation_id=constraints.get("driving_relation_id")
        or graph.nodes[0].relation_id,
        where_predicates=where,
        group_by_expressions=groups,
        qualify_predicates=modifiers.get("qualify_predicates") or [],
        order_by_expressions=orders,
        allow_unresolved_placeholders=False,
        validate_with_explain=explain,
    )


def compile_proposal(session, snap, target, mapping, requires_rule, config):
    from app.core.mapping_sql import MappingSqlService
    from app.core.sttm_builder import STTMBuilderService
    from app.schema.mapping_sql import MappingSqlMappingItem
    from app.schema.sttm_builder import RelationGraphContext
    from app.core.automap_retrieval import AutoMapContext

    graph = RelationGraphContext.model_validate(snap["relation_graph"])
    driving = (
        snap["constraints"].get("driving_relation_id") or graph.nodes[0].relation_id
    )
    expression = mapping.preprocessing_rule
    refs = [
        *mapping.source_attributes,
        *mapping.source_dependencies,
        (
            expression
            if expression
            and str(mapping.preprocessing_rule_type).upper()
            not in {"DIRECT", "IDENTITY", "VALUE"}
            else None
        ),
    ]
    if STTMBuilderService._outer_source_binding_error(graph, driving, refs):
        return {"valid": False, "code": "source_scope_or_connectivity_invalid"}
    resolved = MappingSqlService._resolved_placeholder_sql(graph)
    placeholders = MappingSqlService._placeholders_in_sql(expression or "")
    if mapping.mapping_mode == "attribute":
        placeholders.add("$" + str(mapping.attribute_name).lstrip("$"))
    if any(value.upper() not in resolved for value in placeholders):
        return {"valid": False, "code": "missing_business_input"}
    if mapping.mapping_mode == "attribute":
        bindings = [
            binding
            for binding in graph.value_bindings
            if binding.value.upper()
            == ("$" + str(mapping.attribute_name).lstrip("$")).upper()
        ]
        if (
            not bindings
            or mapping.constant_value != bindings[0].value
            or not mapping.value_binding_ids
            or any(
                not any(
                    value in {binding.binding_id, binding.value} for binding in bindings
                )
                for value in mapping.value_binding_ids
            )
        ):
            return {"valid": False, "code": "invalid_value_binding"}
    if (
        expression
        and str(mapping.preprocessing_rule_type or "DIRECT").upper()
        in {"DIRECT", "IDENTITY"}
        and expression.upper() not in {"DIRECT", "IDENTITY"}
    ):
        return {"valid": False, "code": "unvalidated_direct_expression"}
    if requires_rule and not mapping.source_attributes:
        return {"valid": False, "code": "missing_selected_sources"}
    item = MappingSqlMappingItem(
        target_column=snap["targets"][target]["name"],
        target_type=snap["targets"][target]["attribute"].get("target_data_type"),
        source_columns=mapping.source_attributes,
        source_dependencies=mapping.source_dependencies,
        mapping_mode=mapping.mapping_mode,
        constant_value=mapping.constant_value,
        attribute_name=mapping.attribute_name,
        value_binding_ids=mapping.value_binding_ids,
        expression=mapping.source_attributes[0] if requires_rule else expression,
        rule=(
            "Direct"
            if requires_rule
            else str(mapping.preprocessing_rule_type or "Direct")
        ),
    )
    try:
        result = MappingSqlService(session=None, analyst_client=None).compile(
            compile_request(snap, [item])
        )
        if not result.ready or not result.valid:
            return {"valid": False, "code": "mapping_not_ready"}
        if session is not None:
            session.sql("EXPLAIN USING TEXT " + result.preview_sql).collect(
                statement_params={
                    "STATEMENT_TIMEOUT_IN_SECONDS": str(
                        config.get("validation_seconds", 10)
                    ),
                    "LOCK_TIMEOUT": "1",
                }
            )
        return {
            "valid": True,
            "compiled_hash": digest(result.canonical_preview_sql or result.preview_sql),
        }
    except Exception:
        return {
            "valid": False,
            "code": "mapping_compile_failed",
            "stage": "sql_compilation",
        }
