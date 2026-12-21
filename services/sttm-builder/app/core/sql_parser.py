"""Server-side SQL parser using sqlglot.

Handles full DDL/DML/CTEs — not just SELECT like the client-side parser.
Extracts tables, column mappings, joins, transformations, and business rules.
"""
from __future__ import annotations

import logging
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

try:
    import sqlglot
    from sqlglot import exp
    HAS_SQLGLOT = True
except ImportError:
    HAS_SQLGLOT = False
    logger.warning("sqlglot not installed — SQL parsing will use fallback regex")


@dataclass
class ColumnMapping:
    source_table: str | None
    source_column: str
    target_alias: str | None
    transformation: str | None = None
    source_columns: list[str] = field(default_factory=list)
    mapping_mode: str = "source"
    constant_value: str | None = None
    target_table: str | None = None
    target_sql_name: str | None = None
    bound_expression: str | None = None
    physical_source_columns: list[str] = field(default_factory=list)
    lineage_path: list[dict[str, Any]] = field(default_factory=list)
    unresolved_references: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_table": self.source_table,
            "source_column": self.source_column,
            "target_alias": self.target_alias,
            "target_sql_name": self.target_sql_name,
            "transformation": self.transformation,
            "bound_expression": self.bound_expression,
            "source_columns": self.source_columns,
            "mapping_mode": self.mapping_mode,
            "constant_value": self.constant_value,
            "target_table": self.target_table,
            "physical_source_columns": self.physical_source_columns,
            "lineage_path": self.lineage_path,
            "unresolved_references": self.unresolved_references,
        }


@dataclass
class JoinPattern:
    join_type: str
    left_table: str
    right_table: str
    condition: str
    keys: list[str] = field(default_factory=list)
    # "outer" for joins in the final query, otherwise the owning CTE name or
    # "subquery". Only outer joins belong on the workspace relationship canvas.
    scope: str = "outer"
    key_pairs: list[dict[str, str]] = field(default_factory=list)
    column_pairs: list[dict[str, str]] = field(default_factory=list)
    scope_aliases: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "join_type": self.join_type,
            "left_table": self.left_table,
            "right_table": self.right_table,
            "condition": self.condition,
            "keys": self.keys,
            "scope": self.scope,
            "key_pairs": self.key_pairs,
            "column_pairs": self.column_pairs,
            "scope_aliases": self.scope_aliases,
        }


@dataclass
class CTEDefinition:
    name: str
    purpose: str
    tables_referenced: list[str] = field(default_factory=list)
    sql_text: str | None = None
    dependencies: list[str] = field(default_factory=list)
    is_derived_source: bool = False
    output_columns: list[dict[str, Any]] = field(default_factory=list)
    grain_evidence: list[str] = field(default_factory=list)
    downstream_consumers: list[str] = field(default_factory=list)
    derived_source_candidate: bool = False
    derived_source_reasons: list[str] = field(default_factory=list)
    driving_relation: str | None = None
    definition_sql: str | None = None
    scope_id: str | None = None
    scope_contract: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "driving_relation": self.driving_relation,
            "definition_sql": self.definition_sql,
            "scope_id": self.scope_id,
            "scope_contract": self.scope_contract,
            "purpose": self.purpose,
            "tables_referenced": self.tables_referenced,
            "sql_text": self.sql_text,
            "dependencies": self.dependencies,
            "is_derived_source": self.is_derived_source,
            "output_columns": self.output_columns,
            "grain_evidence": self.grain_evidence,
            "downstream_consumers": self.downstream_consumers,
            "derived_source_candidate": self.derived_source_candidate,
            "derived_source_reasons": self.derived_source_reasons,
        }


@dataclass
class BusinessRule:
    rule_type: str  # 'case_expression', 'where_filter', 'window_function'
    description: str
    sql_fragment: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_type": self.rule_type,
            "description": self.description,
            "sql_fragment": self.sql_fragment,
        }


@dataclass
class SqlVariableBinding:
    """A typed, reviewable project-value candidate declared by Snowflake SET."""

    name: str
    raw_expression: str
    resolved_value: str | None
    inferred_type: str
    usage_roles: list[str] = field(default_factory=list)
    reference_count: int = 0
    classification: str = "mapping_value"
    project_value_candidate: bool = True
    approval_status: str = "draft"

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": f"sql_variable:{self.name.lower()}",
            "name": self.name,
            "placeholder": f"${self.name}",
            "raw_expression": self.raw_expression,
            "resolved_value": self.resolved_value,
            "inferred_type": self.inferred_type,
            "usage_roles": self.usage_roles,
            "reference_count": self.reference_count,
            "classification": self.classification,
            "project_value_candidate": self.project_value_candidate,
            "approval_status": self.approval_status,
            "action_contract": {
                "action": (
                    "upsert_project_attribute"
                    if self.project_value_candidate
                    else "retain_as_sql_parameter"
                ),
                "scope": "project" if self.project_value_candidate else "document",
                "requires_review": True,
            },
            "provenance": "deterministic_sql_set_assignment",
        }


@dataclass
class ParsedSqlDocument:
    document_version: str = "3.0"
    source_tables: list[str] = field(default_factory=list)
    target_table: str | None = None
    preview_sql: str | None = None
    column_mappings: list[ColumnMapping] = field(default_factory=list)
    join_patterns: list[JoinPattern] = field(default_factory=list)
    ctes: list[CTEDefinition] = field(default_factory=list)
    business_rules: list[BusinessRule] = field(default_factory=list)
    transformations: list[str] = field(default_factory=list)
    sql_dialect: str = "snowflake"
    parse_warnings: list[str] = field(default_factory=list)
    table_aliases: dict[str, str] = field(default_factory=dict)
    variables: dict[str, str] = field(default_factory=dict)
    variable_bindings: list[SqlVariableBinding] = field(default_factory=list)
    lineage_diagnostics: list[dict[str, Any]] = field(default_factory=list)
    knowledge_graph: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: {"nodes": [], "edges": []}
    )
    target_binding: dict[str, Any] = field(default_factory=dict)
    # Relation in the outer FROM clause (may be a CTE name) and the physical
    # table reached by following CTE FROM clauses down to storage.
    driving_relation: str | None = None
    driving_physical_table: str | None = None
    # CTEs + outer FROM/JOIN/WHERE with a star projection: the relation
    # graph without target transformations.
    source_query_sql: str | None = None
    source_clause_diagnostics: list[str] = field(default_factory=list)
    use_context: dict[str, str | None] = field(
        default_factory=lambda: {"database": None, "schema": None}
    )
    # Outer-query alias -> relation (CTE name or qualified table) and the outer
    # query-shaping clauses, rendered without their keywords.
    outer_relation_aliases: dict[str, str] = field(default_factory=dict)
    outer_where_sql: str | None = None
    outer_group_by_sql: str | None = None
    outer_order_by_sql: str | None = None
    query_scopes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_version": self.document_version,
            "query_scopes": self.query_scopes,
            "source_tables": self.source_tables,
            "target_table": self.target_table,
            "preview_sql": self.preview_sql,
            "source_query_sql": self.source_query_sql,
            "source_clause_diagnostics": self.source_clause_diagnostics,
            "driving_relation": self.driving_relation,
            "driving_physical_table": self.driving_physical_table,
            "use_context": self.use_context,
            "outer_relation_aliases": self.outer_relation_aliases,
            "outer_where_sql": self.outer_where_sql,
            "outer_group_by_sql": self.outer_group_by_sql,
            "outer_order_by_sql": self.outer_order_by_sql,
            "column_mappings": [m.to_dict() for m in self.column_mappings],
            "join_patterns": [j.to_dict() for j in self.join_patterns],
            "ctes": [c.to_dict() for c in self.ctes],
            "business_rules": [r.to_dict() for r in self.business_rules],
            "transformations": self.transformations,
            "sql_dialect": self.sql_dialect,
            "parse_warnings": self.parse_warnings,
            "table_aliases": self.table_aliases,
            "variables": self.variables,
            "variable_bindings": [item.to_dict() for item in self.variable_bindings],
            "lineage_diagnostics": self.lineage_diagnostics,
            "knowledge_graph": self.knowledge_graph,
            "target_binding": self.target_binding,
            "stats": {
                "tables": len(self.source_tables),
                "columns": len(self.column_mappings),
                "joins": len(self.join_patterns),
                "ctes": len(self.ctes),
                "rules": len(self.business_rules),
                "variables": len(self.variable_bindings),
            },
        }


def active_sql_lineage(sql: str, parsed: ParsedSqlDocument) -> tuple[list[str], set[str]]:
    """Return physical references and CTEs reachable from the final query."""
    if not HAS_SQLGLOT:
        return list(parsed.source_tables), {item.name.upper() for item in parsed.ctes}
    try:
        # The parser's preview is the read query inside saved INSERT SQL.
        # Inspecting the wrapper as a SELECT would miss its active CTE closure.
        statements = sqlglot.parse(parsed.preview_sql or sql, read="snowflake")
    except Exception:
        return list(parsed.source_tables), {item.name.upper() for item in parsed.ctes}
    query = next((item for item in reversed(statements) if isinstance(item, exp.Query)), None)
    if query is None:
        return list(parsed.source_tables), {item.name.upper() for item in parsed.ctes}

    def immediate_tables(select: exp.Expression) -> list[str]:
        from_clause = select.args.get("from_") or select.args.get("from")
        relations = [from_clause.this] if from_clause is not None else []
        relations.extend(join.this for join in select.args.get("joins") or [])
        return [
            ".".join(part for part in (item.catalog, item.db, item.name) if part)
            for item in relations if isinstance(item, exp.Table)
        ]

    ctes = {item.name.upper(): item for item in parsed.ctes}
    pending = immediate_tables(query)
    visited_ctes: set[str] = set()
    physical: list[str] = []
    while pending:
        reference = pending.pop(0)
        cte = ctes.get(reference.upper())
        if cte is None:
            physical.append(reference)
        elif cte.name.upper() not in visited_ctes:
            visited_ctes.add(cte.name.upper())
            pending.extend([*cte.tables_referenced, *cte.dependencies])
    return list(dict.fromkeys(physical)), visited_ctes


def parse_sql_document(sql_text: str) -> ParsedSqlDocument:
    """Parse a SQL document and extract all structural information."""
    normalized_sql, scripting_warnings, variables, variable_bindings = _normalize_snowflake_scripting(
        sql_text
    )
    if HAS_SQLGLOT:
        result = _parse_with_sqlglot(normalized_sql)
    else:
        result = _parse_with_regex(normalized_sql)
    result.parse_warnings.extend(scripting_warnings)
    result.variables = variables
    result.variable_bindings = variable_bindings
    result.preview_sql = _inline_declared_variables(result.preview_sql, variable_bindings)
    result.source_query_sql = _inline_declared_variables(
        result.source_query_sql, variable_bindings
    )
    result.outer_where_sql = _inline_declared_variables(
        result.outer_where_sql, variable_bindings
    )
    for cte in result.ctes:
        cte.sql_text = _inline_declared_variables(cte.sql_text, variable_bindings)
        cte.definition_sql = _inline_declared_variables(cte.definition_sql, variable_bindings)
        cte.scope_contract = _bind_scope_sql(cte.scope_contract, variable_bindings)
    result.query_scopes = [_bind_scope_sql(scope, variable_bindings) for scope in result.query_scopes]
    _attach_variable_evidence(result)
    return result


def _inline_declared_variables(
    sql_text: str | None, bindings: list[SqlVariableBinding]
) -> str | None:
    if not sql_text:
        return sql_text
    replacements: dict[str, str] = {}
    for binding in bindings:
        if binding.resolved_value is None:
            continue
        value = binding.resolved_value
        if binding.inferred_type in {"INT", "FLOAT", "DECIMAL", "NUMBER", "BOOLEAN"} or value.upper() == "NULL":
            replacements[binding.name.upper()] = value
        else:
            replacements[binding.name.upper()] = "'" + value.replace("'", "''") + "'"
    token_pattern = re.compile(
        r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*[\s\S]*?\*/|\$\$[\s\S]*?\$\$|(?<![A-Za-z0-9_])[@$]([A-Za-z_][A-Za-z0-9_]*)"
    )
    return token_pattern.sub(
        lambda match: replacements.get(match.group(1).upper(), match.group(0))
        if match.group(1) else match.group(0),
        sql_text,
    )


def _bind_scope_sql(scope: dict[str, Any], bindings: list[SqlVariableBinding]) -> dict[str, Any]:
    """Keep executable bodies and the facts projected from them in one binding state."""
    sql_fields = {"sql", "definition_sql", "executable_sql", "predicate", "projection_sql"}

    def visit(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            result = {name: visit(item, name) for name, item in value.items()}
            authored = value.get("predicate")
            if isinstance(authored, str) and result.get("predicate") != authored:
                result["predicate_raw"] = authored
            if result.get("definition_sql") and "definition_hash" in result:
                result["definition_hash"] = hashlib.sha256(result["definition_sql"].encode("utf-8")).hexdigest()
            return result
        if isinstance(value, list):
            return [visit(item, key) for item in value]
        if isinstance(value, str) and key in sql_fields:
            return _inline_declared_variables(value, bindings)
        return value

    resolved = visit(scope)
    if isinstance(resolved.get("clauses"), dict):
        resolved["clauses"] = {key: _inline_declared_variables(value, bindings) for key, value in resolved["clauses"].items()}
    return resolved


def bind_sql_document_context(
    parsed: ParsedSqlDocument,
    *,
    workspace_target: str | None = None,
    target_hint: str | None = None,
) -> ParsedSqlDocument:
    """Bind a SELECT projection to the authoritative workspace target.

    Parsing remains independent of UI state. This post-parse binding preserves
    SQL-declared targets as evidence while allowing a selected target to own the
    mapping identity for reference SELECT statements.
    """
    selected = str(workspace_target or "").strip()
    hinted = str(target_hint or "").strip()
    declared = str(parsed.target_table or "").strip()
    resolved = selected or hinted or declared or ""
    source = (
        "workspace_selection"
        if selected
        else "explicit_upload_hint"
        if hinted
        else "sql_write_target"
        if declared
        else "unresolved"
    )
    conflicts: list[dict[str, str]] = []
    if selected and declared and selected.upper() != declared.upper():
        conflicts.append(
            {
                "kind": "target_conflict",
                "authoritative_target": selected,
                "sql_declared_target": declared,
            }
        )
    if selected and hinted and selected.upper() != hinted.upper():
        conflicts.append(
            {
                "kind": "target_hint_conflict",
                "authoritative_target": selected,
                "target_hint": hinted,
            }
        )
    parsed.target_binding = {
        "status": "resolved" if resolved else "unresolved",
        "target_table": resolved or None,
        "binding_source": source,
        "sql_declared_target": declared or None,
        "conflicts": conflicts,
    }
    if conflicts:
        parsed.parse_warnings.append(
            "The selected workspace target differs from target evidence in the SQL upload; "
            "the workspace selection was retained for review."
        )
    parsed.target_table = resolved or None
    for mapping in parsed.column_mappings:
        mapping.target_table = resolved or None

    if not resolved:
        return parsed
    graph = parsed.knowledge_graph
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    edges = graph.get("edges") if isinstance(graph, dict) else None
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return parsed
    replacements: dict[str, str] = {}
    for graph_node in nodes:
        if not isinstance(graph_node, dict):
            continue
        old_id = str(graph_node.get("id") or "")
        kind = str(graph_node.get("kind") or "")
        attributes = graph_node.get("attributes")
        attributes = attributes if isinstance(attributes, dict) else {}
        if kind == "target_table":
            new_id = f"target_table:{resolved.upper()}"
            graph_node["id"] = new_id
            attributes["fqn"] = resolved
            replacements[old_id] = new_id
        elif kind == "target_column":
            column = str(attributes.get("column") or old_id.rsplit(".", 1)[-1])
            new_id = f"target_column:{resolved}.{column}".upper()
            graph_node["id"] = new_id
            attributes["table"] = resolved
            replacements[old_id] = new_id
        graph_node["attributes"] = attributes
    for graph_edge in edges:
        if not isinstance(graph_edge, dict):
            continue
        graph_edge["source"] = replacements.get(
            str(graph_edge.get("source") or ""),
            graph_edge.get("source"),
        )
        graph_edge["target"] = replacements.get(
            str(graph_edge.get("target") or ""),
            graph_edge.get("target"),
        )
    return parsed


_IDENTIFIER_CALL = re.compile(r"(?is)IDENTIFIER\s*\(([^()]*)\)")


def _set_assignment_spans(sql_text: str) -> list[tuple[int, int, str, str]]:
    """Use token boundaries so same-line SETs and semicolons in strings are safe."""
    from sqlglot.tokens import TokenType
    tokens = sqlglot.Dialect.get_or_raise("snowflake").tokenize(sql_text)
    spans = []
    start = 0
    for index, token in enumerate(tokens):
        if token.token_type != TokenType.SEMICOLON and index != len(tokens) - 1:
            continue
        statement = tokens[start:index] if token.token_type == TokenType.SEMICOLON else tokens[start:index + 1]
        start = index + 1
        if (len(statement) < 4 or statement[0].text.upper() != "SET"
                or statement[2].token_type != TokenType.EQ
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", statement[1].text)):
            continue
        spans.append((statement[0].start, token.end + 1, statement[1].text,
                      sql_text[statement[3].start:statement[-1].end + 1]))
    return spans


def _split_snowflake_concat(expression: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(expression):
        char = expression[index]
        if char in {"'", '"'}:
            if quote == char and index + 1 < len(expression) and expression[index + 1] == char:
                current.extend((char, char))
                index += 2
                continue
            quote = None if quote == char else (char if quote is None else quote)
        if quote is None and expression[index:index + 2] == "||":
            parts.append("".join(current).strip())
            current = []
            index += 2
            continue
        current.append(char)
        index += 1
    parts.append("".join(current).strip())
    return parts


def _split_function_args(expression: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quote: str | None = None
    depth = 0
    index = 0
    while index < len(expression):
        char = expression[index]
        if char in {"'", '"'}:
            if quote == char and index + 1 < len(expression) and expression[index + 1] == char:
                current.extend((char, char))
                index += 2
                continue
            quote = None if quote == char else (char if quote is None else quote)
        elif quote is None:
            if char == "(":
                depth += 1
            elif char == ")":
                depth = max(0, depth - 1)
            elif char == "," and depth == 0:
                parts.append("".join(current).strip())
                current = []
                index += 1
                continue
        current.append(char)
        index += 1
    parts.append("".join(current).strip())
    return [part for part in parts if part]


def _evaluate_snowflake_identifier_expression(
    expression: str,
    variables: dict[str, str],
) -> str | None:
    expression = expression.strip()
    concat_call = re.fullmatch(r"(?is)CONCAT\s*\((.*)\)", expression)
    if concat_call:
        values = [
            _evaluate_snowflake_identifier_expression(part, variables)
            for part in _split_function_args(concat_call.group(1))
        ]
        if any(value is None for value in values):
            return None
        return "".join(value or "" for value in values).strip() or None

    values: list[str] = []
    for raw_part in _split_snowflake_concat(expression):
        part = raw_part.strip()
        if not part:
            continue
        if part.startswith("$"):
            value = variables.get(part[1:].upper())
            if value is None:
                return None
            values.append(value)
            continue
        if len(part) >= 2 and part[0] == part[-1] and part[0] in {"'", '"'}:
            quote = part[0]
            values.append(part[1:-1].replace(quote * 2, quote))
            continue
        nested = re.fullmatch(r"(?is)IDENTIFIER\s*\((.*)\)", part)
        if nested:
            value = _evaluate_snowflake_identifier_expression(nested.group(1), variables)
            if value is None:
                return None
            values.append(value)
            continue
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*", part):
            values.append(part)
            continue
        return None
    value = "".join(values).strip()
    return value or None


def _evaluate_snowflake_variable_expression(
    expression: str,
    variables: dict[str, str],
) -> str | None:
    """Resolve static SET values while retaining identifier-expression support."""
    value = expression.strip()
    quoted = re.fullmatch(r"(?s)'((?:''|[^'])*)'", value)
    if quoted:
        return quoted.group(1).replace("''", "'")
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", value):
        return value
    if value.upper() in {"TRUE", "FALSE", "NULL"}:
        return value.upper()
    typed_literal = re.fullmatch(
        r"(?is)(?:DATE|TIME|TIMESTAMP(?:_(?:NTZ|LTZ|TZ))?)\s*'((?:''|[^'])*)'",
        value,
    )
    if typed_literal:
        return typed_literal.group(1).replace("''", "'")
    return _evaluate_snowflake_identifier_expression(value, variables)


def _infer_snowflake_variable_type(raw_expression: str, resolved_value: str | None) -> str:
    raw = raw_expression.strip()
    upper = raw.upper()
    if upper == "NULL":
        return "VARIANT"
    if upper in {"TRUE", "FALSE"}:
        return "BOOLEAN"
    if re.fullmatch(r"[-+]?\d+", raw):
        return "INT"
    if re.fullmatch(r"[-+]?\d+\.\d+", raw):
        return "DECIMAL"
    typed = re.match(r"(?is)^(DATE|TIME|TIMESTAMP(?:_(?:NTZ|LTZ|TZ))?)\s*'", raw)
    if typed:
        return typed.group(1).upper()
    candidate = str(resolved_value or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate):
        return "DATE"
    return "VARCHAR"


def _variable_usage_roles(sql_without_set: str, name: str) -> tuple[list[str], int]:
    placeholder = re.compile(rf"\${re.escape(name)}\b", re.IGNORECASE)
    reference_count = len(placeholder.findall(sql_without_set))
    roles: set[str] = set()
    for identifier in _IDENTIFIER_CALL.finditer(sql_without_set):
        if placeholder.search(identifier.group(1)):
            roles.add("physical_identifier")
    for line in sql_without_set.splitlines():
        reference = placeholder.search(line)
        if not reference:
            continue
        upper = line.upper()
        if " WHERE " in f" {upper} " or upper.lstrip().startswith(("AND ", "OR ")):
            roles.add("filter")
        if " JOIN " in f" {upper} " or upper.lstrip().startswith("ON "):
            roles.add("relationship")
        select_index = upper.find("SELECT")
        from_index = upper.find("FROM")
        placeholder_in_projection = (
            select_index >= 0
            and reference.start() > select_index
            and (from_index < 0 or reference.start() < from_index)
        )
        if placeholder_in_projection or " AS " in upper[reference.start():]:
            roles.add("projection_or_transformation")
    if reference_count and not roles:
        roles.add("expression")
    if not reference_count:
        roles.add("declared_unused")
    return sorted(roles), reference_count


def _attach_variable_evidence(result: ParsedSqlDocument) -> None:
    """Connect SET declarations to deterministic graph value bindings."""
    graph = result.knowledge_graph
    nodes = graph.setdefault("nodes", [])
    edges = graph.setdefault("edges", [])
    value_nodes = {
        str((node.get("attributes") or {}).get("value") or "").upper(): str(node.get("id") or "")
        for node in nodes
        if isinstance(node, dict) and str(node.get("kind") or "") == "value_binding"
    }
    existing_ids = {str(node.get("id") or "") for node in nodes if isinstance(node, dict)}
    edge_ids = {str(edge.get("id") or "") for edge in edges if isinstance(edge, dict)}
    for binding in result.variable_bindings:
        node_id = f"sql_variable:{binding.name.upper()}"
        if node_id not in existing_ids:
            nodes.append(
                {
                    "id": node_id,
                    "kind": "project_value_candidate" if binding.project_value_candidate else "sql_variable",
                    "attributes": {
                        "name": binding.name,
                        "placeholder": f"${binding.name}",
                        "inferred_type": binding.inferred_type,
                        "usage_roles": binding.usage_roles,
                        "classification": binding.classification,
                        "approval_status": binding.approval_status,
                        "provenance": "deterministic_sql_set_assignment",
                    },
                }
            )
            existing_ids.add(node_id)
        value_node = value_nodes.get(f"${binding.name}".upper())
        if value_node:
            edge_id = _stable_node_id("edge", [node_id, "binds", value_node])
            if edge_id not in edge_ids:
                edges.append(
                    {
                        "id": edge_id,
                        "source": node_id,
                        "relation": "binds",
                        "target": value_node,
                        "attributes": {"requires_review": True},
                    }
                )
                edge_ids.add(edge_id)


def _normalize_snowflake_scripting(
    sql_text: str,
) -> tuple[str, list[str], dict[str, str], list[SqlVariableBinding]]:
    """Resolve static SET variables used by IDENTIFIER for structural parsing only."""
    variables: dict[str, str] = {}
    assignments: list[tuple[str, str, str | None]] = []
    assignment_spans = _set_assignment_spans(sql_text)
    for _, _, name, expression in assignment_spans:
        raw_expression = expression.strip()
        value = _evaluate_snowflake_variable_expression(raw_expression, variables)
        if value is not None:
            variables[name.upper()] = value
        assignments.append((name, raw_expression, value))

    sql_without_set = sql_text
    for start, end, _, _ in reversed(assignment_spans):
        sql_without_set = sql_without_set[:start] + sql_without_set[end:]
    variable_bindings: list[SqlVariableBinding] = []
    for name, raw_expression, value in assignments:
        usage_roles, reference_count = _variable_usage_roles(sql_without_set, name)
        identifier_only = bool(usage_roles) and set(usage_roles) <= {
            "physical_identifier",
            "declared_unused",
        }
        classification = (
            "environment_identifier"
            if identifier_only and "physical_identifier" in usage_roles
            else "declared_unused"
            if reference_count == 0
            else "mapping_value"
        )
        variable_bindings.append(
            SqlVariableBinding(
                name=name,
                raw_expression=raw_expression,
                resolved_value=value,
                inferred_type=_infer_snowflake_variable_type(raw_expression, value),
                usage_roles=usage_roles,
                reference_count=reference_count,
                classification=classification,
                project_value_candidate=(
                    value is not None and classification != "environment_identifier"
                ),
            )
        )

    normalized = sql_text
    partially_resolved: set[str] = set()
    for _ in range(5):
        changed = False

        def replace_identifier(match: re.Match[str]) -> str:
            nonlocal changed
            value = _evaluate_snowflake_identifier_expression(match.group(1), variables)
            if value is None:
                # Deployment scripts often supply database/schema variables at
                # runtime while assigning the physical table name locally. The
                # table suffix is still enough for MappingSqlService to resolve
                # against the selected/known FQNs without guessing a schema.
                for part in reversed(_split_snowflake_concat(match.group(1))):
                    token = part.strip()
                    candidate = (
                        variables.get(token[1:].upper())
                        if token.startswith("$")
                        else None
                    )
                    if candidate and re.fullmatch(
                        r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*",
                        candidate,
                    ):
                        partially_resolved.add(match.group(1).strip())
                        changed = True
                        return candidate
                return match.group(0)
            changed = True
            return value

        normalized = _IDENTIFIER_CALL.sub(replace_identifier, normalized)
        if not changed:
            break

    unresolved = sorted(
        {
            match.group(1).strip()
            for match in _IDENTIFIER_CALL.finditer(normalized)
            if "$" in match.group(1)
        }
    )
    warnings = []
    if partially_resolved:
        warnings.append(
            "Runtime database/schema variables were unavailable; table suffixes were resolved "
            "against the selected workspace: " + ", ".join(sorted(partially_resolved)[:8])
        )
    if unresolved:
        warnings.append(
            "Some dynamic IDENTIFIER expressions could not be resolved for visual synchronization: "
            + ", ".join(unresolved[:8])
        )
    return normalized, warnings, dict(sorted(variables.items())), variable_bindings


class AuthoredSqlPreparationError(ValueError):
    """A safe Auto-map preparation message that contains no uploaded SQL."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _use_location(stmt, database, schema):
    location = stmt.this
    kind_node = stmt.args.get("kind")
    kind = str(getattr(kind_node, "name", kind_node) or "").strip().upper()
    if isinstance(location, exp.Table) and kind in {"", "DATABASE", "SCHEMA"}:
        if kind == "SCHEMA" or (not kind and location.db):
            return location.args.get("db") or database, location.this
        return location.this, None
    return database, schema


def _qualify_script_tables(stmt, current_database, current_schema):
    # Classify CTE references by lexical scope, not an uppercased name set:
    # quoted aliases retain case and qualified physical names may share it.
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
    from sqlglot.optimizer.scope import Scope, traverse_scope
    binding_stmt = stmt.copy()
    original_by_copy = {id(copy): original for original, copy in zip(stmt.walk(), binding_stmt.walk())}
    normalize_identifiers(binding_stmt, dialect="snowflake")
    cte_reference_ids = {
        id(original_by_copy[id(node)])
        for scope in traverse_scope(binding_stmt)
        for node, source in scope.selected_sources.values()
        if isinstance(node, exp.Table) and isinstance(source, Scope)
    }
    for table in stmt.find_all(exp.Table):
        if id(table) in cte_reference_ids:
            continue
        if current_schema is not None and not table.db:
            table.set("db", current_schema.copy())
        if current_database is not None and not table.catalog and table.db:
            table.set("catalog", current_database.copy())
    return cte_reference_ids


def prepare_authored_mapping_sql(
    sql: str, *, project_value_names: set[str] | None = None,
) -> tuple[str, list[SqlVariableBinding]]:
    """Prepare one authored query using the upload parser's SET and USE semantics."""
    from sqlglot.errors import SqlglotError
    from sqlglot.tokens import TokenType

    try:
        tokens = sqlglot.Dialect.get_or_raise("snowflake").tokenize(sql)
        first_query = next(
            (token.start for index, token in enumerate(tokens)
             if (index == 0 or tokens[index - 1].token_type == TokenType.SEMICOLON)
             and token.text.upper() not in {"SET", "USE"} and token.token_type != TokenType.SEMICOLON),
            len(sql),
        )
        has_preamble = any(
            token.text.upper() in {"SET", "USE"}
            for index, token in enumerate(tokens)
            if index == 0 or tokens[index - 1].token_type == TokenType.SEMICOLON
        )
        if not has_preamble:
            return sql, []
        spans = _set_assignment_spans(sql)
        if any(start >= first_query for start, _, _, _ in spans):
            raise AuthoredSqlPreparationError(
                "sql_script_set_order",
                "Move the SET declarations before the final query.",
            )
        normalized, warnings, _, bindings = _normalize_snowflake_scripting(sql)
        for start, end, _, _ in reversed(_set_assignment_spans(normalized)):
            normalized = normalized[:start] + normalized[end:]
        statements = [
            stmt for stmt in sqlglot.parse(normalized, read="snowflake", error_level=sqlglot.ErrorLevel.RAISE)
            if stmt is not None and not isinstance(stmt, exp.Semicolon)
        ]
        if not statements or any(not isinstance(stmt, exp.Use) for stmt in statements[:-1]):
            raise AuthoredSqlPreparationError(
                "sql_script_query_count", "Keep the SET and USE declarations before one final SELECT or INSERT SELECT.",
            )
        statement = statements[-1]
        query = statement.expression if isinstance(statement, exp.Insert) else statement
        if not isinstance(query, (exp.Select, exp.Union)) or any(
            isinstance(node, (exp.DDL, exp.DML, exp.Command)) for node in query.walk()
        ):
            raise AuthoredSqlPreparationError(
                "sql_script_query_count", "Keep the SET and USE declarations before one final SELECT or INSERT SELECT.",
            )
        if warnings:
            raise AuthoredSqlPreparationError(
                "sql_script_identifier", "Resolve the script's dynamic table names to fully qualified tables in the workspace.",
            )
        database = schema = None
        for use in statements[:-1]:
            database, schema = _use_location(use, database, schema)
        if database is not None or schema is not None:
            _qualify_script_tables(statement, database, schema)
        project_value_names = project_value_names or set()
        final_bindings = {binding.name.upper(): binding for binding in bindings}
        inline = [binding for name, binding in final_bindings.items() if name not in project_value_names]
        if any(binding.reference_count and binding.resolved_value is None for binding in inline):
            raise AuthoredSqlPreparationError(
                "sql_script_value", "Resolve the SET variables used by the final query or supply their project Values.",
            )
        return _inline_declared_variables(_render_sql(statement), inline), list(final_bindings.values())
    except (SqlglotError, KeyError) as exc:
        raise AuthoredSqlPreparationError(
            "sql_script_parse", "Review the uploaded SET declarations and final query, then validate the SQL and retry Auto-map.",
        ) from exc


def _parse_with_sqlglot(sql_text: str) -> ParsedSqlDocument:
    """Full parse using sqlglot AST."""
    result = ParsedSqlDocument()

    try:
        statements = sqlglot.parse(
            sql_text,
            read="snowflake",
            error_level=sqlglot.ErrorLevel.IGNORE,
        )
    except Exception as exc:
        result.parse_warnings.append(f"sqlglot parse error: {exc}")
        return _parse_with_regex(sql_text)

    current_database = current_schema = None
    for statement_index, stmt in enumerate(statements):
        if stmt is None:
            continue
        if isinstance(stmt, exp.Use):
            current_database, current_schema = _use_location(stmt, current_database, current_schema)
            if current_database is not None or current_schema is not None:
                result.use_context = {
                    "database": current_database.name if current_database is not None else None,
                    "schema": current_schema.name if current_schema is not None else None,
                }
            continue

        cte_names = {
            str(cte.alias or "").upper()
            for cte in stmt.find_all(exp.CTE)
            if cte.alias
        }
        cte_reference_ids = _qualify_script_tables(stmt, current_database, current_schema)
        statement_query = None
        if isinstance(stmt, exp.Insert):
            statement_query = stmt.args.get("expression")
        elif isinstance(stmt, (exp.Select, exp.Union)):
            statement_query = stmt
        if statement_query is not None:
            result.preview_sql = _render_sql(statement_query)
        target_names: set[str] = set()
        target_expr = None
        if isinstance(stmt, (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create)):
            target_expr = stmt.this
        if target_expr is not None and not isinstance(target_expr, exp.Table):
            target_expr = target_expr.find(exp.Table)
        if isinstance(target_expr, exp.Table):
            target_name = _qualified_table_name(target_expr)
            if target_name:
                target_names.add(target_name.upper())
                if result.target_table is None:
                    result.target_table = target_name

        # Extract physical source tables, excluding write targets and CTE aliases.
        for table in stmt.find_all(exp.Table):
            table_name = _qualified_table_name(table)
            if (
                table_name
                and table_name.upper() not in target_names
                and id(table) not in cte_reference_ids
                and table_name not in result.source_tables
            ):
                result.source_tables.append(table_name)

        # Keep all CTEs in lineage. Only transformation-bearing CTEs become
        # selectable derived-source candidates in the workspace projection.
        from app.core.query_scope_contract import query_scope_contract
        scope_contract = query_scope_contract(stmt, f"statement:{statement_index}")
        result.query_scopes.extend(scope_contract["scopes"])
        if statement_query is not None:
            _attach_driving_context(statement_query, scope_contract["scopes"], result)
        ctes = list(stmt.find_all(exp.CTE))
        for cte_index, cte in enumerate(ctes):
            cte_name = str(cte.alias or "")
            cte_tables: list[str] = []
            dependencies: list[str] = []
            for t in cte.find_all(exp.Table):
                name = _qualified_table_name(t)
                if id(t) in cte_reference_ids:
                    dependencies.append(name)
                elif name.upper() not in target_names:
                    cte_tables.append(name)
            owned_scope = scope_contract["ctes_by_node"].get(id(cte), {})
            cte_sql = owned_scope.get("executable_sql")
            if not cte_sql:
                result.parse_warnings.append(f"CTE {cte_name} needs scoped SQL review: {owned_scope.get('diagnostics') or 'unresolved scope'}")
            cte_query = cte.this
            has_transform = any(
                True
                for node_type in (
                    exp.Join,
                    exp.Where,
                    exp.Qualify,
                    exp.Group,
                    exp.Order,
                    exp.Window,
                    exp.Case,
                )
                if next(cte_query.find_all(node_type), None) is not None
            )
            cte_select = cte_query.find(exp.Select)
            if cte_select:
                has_transform = has_transform or any(
                    not isinstance(item.this if isinstance(item, exp.Alias) else item, (exp.Column, exp.Star))
                    for item in cte_select.expressions
                )
            cte_top_select = _top_level_select(cte_query)
            result.ctes.append(CTEDefinition(
                name=cte_name,
                purpose=f"CTE referencing {', '.join(cte_tables[:3])}",
                tables_referenced=list(dict.fromkeys(cte_tables)),
                sql_text=cte_sql,
                definition_sql=_render_sql(cte.this),
                scope_id=owned_scope.get("scope_id"),
                scope_contract=owned_scope,
                dependencies=list(dict.fromkeys(dependencies)),
                is_derived_source=has_transform,
                driving_relation=(
                    _from_relation(cte_top_select) if cte_top_select is not None else None
                ),
            ))

        # Extract joins
        table_aliases: dict[str, str] = {}
        for table in stmt.find_all(exp.Table):
            qualified = _qualified_table_name(table)
            if not qualified:
                continue
            table_aliases[table.name.upper()] = qualified
            alias = str(table.alias or "").strip()
            if alias:
                table_aliases[alias.upper()] = qualified
        result.table_aliases.update(table_aliases)
        top_select = _top_level_select(statement_query) if statement_query is not None else None
        for join in stmt.find_all(exp.Join):
            # A bare JOIN is an inner join; labelling it LEFT changed row
            # counts when the uploaded join was replayed on the canvas.
            join_type = "INNER JOIN"
            if join.side:
                join_type = f"{join.side} JOIN"
            elif join.kind:
                join_type = f"{join.kind} JOIN"

            right_table = ""
            right_alias = ""
            joined = join.this
            table_expr = joined if isinstance(joined, exp.Table) else None
            if table_expr is None and isinstance(joined, exp.Expression):
                right_alias = str(getattr(joined, "alias", "") or "")
            if table_expr is not None:
                right_table = _qualified_table_name(table_expr)
                right_alias = str(table_expr.alias or "") or table_expr.name

            # Resolve qualifiers against the join's own SELECT scope so aliases
            # reused across CTEs never bind to a relation from another scope.
            owner_select = _nearest_select(join)
            scope_aliases = (
                _scope_relations(owner_select)[0] if owner_select is not None else table_aliases
            )
            owner_cte = _nearest_ancestor(join, exp.CTE)
            if owner_cte is not None:
                scope = str(owner_cte.alias or "") or "subquery"
            elif top_select is not None and owner_select is top_select:
                scope = "outer"
            else:
                scope = "subquery"

            condition = ""
            on_clause = join.args.get("on")
            if on_clause:
                condition = _render_sql(on_clause)

            keys = []
            referenced_tables: list[str] = []
            if on_clause:
                for col in on_clause.find_all(exp.Column):
                    keys.append(_render_sql(col))
                    qualifier = str(col.table or "").strip().upper()
                    resolved = scope_aliases.get(qualifier) or table_aliases.get(qualifier)
                    if resolved and resolved not in referenced_tables:
                        referenced_tables.append(resolved)

            left_table = next(
                (
                    value
                    for value in referenced_tables
                    if value.upper() != right_table.upper()
                ),
                "",
            )
            column_pairs: list[dict[str, str]] = []
            # Keys are individual column references, not SQL predicates.
            # Keep only scoped equality pairs from an AND-only ON clause so
            # historical evidence never invents a join from adjacent keys.
            if on_clause is not None and on_clause.find(exp.Or) is None:
                for predicate in on_clause.find_all(exp.EQ):
                    left_column, right_column = predicate.this, predicate.expression
                    if not isinstance(left_column, exp.Column) or not isinstance(right_column, exp.Column):
                        continue
                    left_source = scope_aliases.get(str(left_column.table or "").upper())
                    right_source = scope_aliases.get(str(right_column.table or "").upper())
                    if left_source == left_table and right_source == right_table:
                        column_pairs.append({
                            "left_column": left_column.name,
                            "right_column": right_column.name,
                        })
                    elif left_source == right_table and right_source == left_table:
                        column_pairs.append({
                            "left_column": right_column.name,
                            "right_column": left_column.name,
                        })

            result.join_patterns.append(JoinPattern(
                join_type=join_type,
                left_table=left_table,
                right_table=right_table,
                condition=condition,
                keys=keys,
                scope=scope,
                column_pairs=column_pairs,
                scope_aliases=dict(scope_aliases),
                key_pairs=_oriented_key_pairs(
                    on_clause,
                    right_alias=right_alias,
                    right_table=right_table,
                    scope_aliases=scope_aliases,
                ),
            ))

        # The outer SELECT is the mapping projection. stmt.find(Select) returns
        # the first nested CTE SELECT and silently creates the wrong mappings.
        select = _top_level_select(statement_query) if statement_query is not None else _top_level_select(stmt)
        if select:
            statement_mappings: list[ColumnMapping] = []
            for col_expr in select.expressions:
                mapping = _extract_column_mapping(col_expr)
                if mapping:
                    mapping.target_table = result.target_table
                    result.column_mappings.append(mapping)
                    statement_mappings.append(mapping)
            _enrich_lineage_v3(
                stmt=stmt,
                outer_select=select,
                mappings=statement_mappings,
                cte_definitions=result.ctes[-len(ctes):] if ctes else [],
                result=result,
            )

        # Extract CASE expressions as business rules
        for case_expr in stmt.find_all(exp.Case):
            sql_frag = _render_sql(case_expr)
            result.business_rules.append(BusinessRule(
                rule_type="case_expression",
                description=f"CASE expression with {len(list(case_expr.find_all(exp.If)))} conditions",
                sql_fragment=sql_frag,
            ))

        # Preserve query-shaping clauses across nested queries and CTEs.
        for where in stmt.find_all(exp.Where):
            result.business_rules.append(BusinessRule(
                rule_type="where_filter",
                description="WHERE clause filter",
                sql_fragment=_render_sql(where),
            ))

        for qualify in stmt.find_all(exp.Qualify):
            result.business_rules.append(BusinessRule(
                rule_type="qualify_filter",
                description="QUALIFY deduplication/filter",
                sql_fragment=_render_sql(qualify),
            ))

        for group in stmt.find_all(exp.Group):
            result.business_rules.append(BusinessRule(
                rule_type="grouping",
                description="GROUP BY clause",
                sql_fragment=_render_sql(group),
            ))

        for order in stmt.find_all(exp.Order):
            result.business_rules.append(BusinessRule(
                rule_type="sorting",
                description="ORDER BY clause",
                sql_fragment=_render_sql(order),
            ))

        # Extract window functions
        for window in stmt.find_all(exp.Window):
            result.business_rules.append(BusinessRule(
                rule_type="window_function",
                description=f"Window: {_render_sql(window.this)[:50]}",
                sql_fragment=_render_sql(window)[:300],
            ))

        # Detect transformations
        _detect_transformations(stmt, result)

    return result


def _render_sql(expression: Any) -> str:
    return expression.sql(
        dialect="snowflake",
        unsupported_level=sqlglot.ErrorLevel.IGNORE,
    )


def _qualified_table_name(table: Any) -> str:
    return ".".join(part.sql(dialect="snowflake") for part in table.parts)


def _has_ancestor(node: Any, ancestor_type: type[Any]) -> bool:
    return _nearest_ancestor(node, ancestor_type) is not None


def _nearest_ancestor(node: Any, ancestor_type: type[Any]) -> Any | None:
    parent = getattr(node, "parent", None)
    while parent is not None:
        if isinstance(parent, ancestor_type):
            return parent
        parent = getattr(parent, "parent", None)
    return None


def _top_level_select(query: Any) -> Any | None:
    """Return the SELECT that owns the outer FROM of a query.

    For set operations the left-most branch owns the projection shape.
    """
    current = query
    while current is not None:
        if isinstance(current, exp.Select):
            return current
        if isinstance(current, exp.Subquery):
            current = current.this
        elif isinstance(current, exp.Union):
            current = current.left
        else:
            return None
    return None


def _from_relation(select: Any) -> str | None:
    from_clause = select.args.get("from_") or select.args.get("from")
    relation = getattr(from_clause, "this", None)
    if isinstance(relation, exp.Table):
        return _qualified_table_name(relation) or None
    return None


def _identifier_identity(identifier: Any) -> str:
    return identifier.name if identifier.args.get("quoted") else identifier.name.upper()


def _source_input_columns(select: Any) -> tuple[set[str], bool]:
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
    from sqlglot.optimizer.scope import Scope, build_scope

    scope = build_scope(normalize_identifiers(select.copy(), dialect="snowflake"))
    if scope is None:
        return set(), False

    def selected_sources(owner):
        try:
            return {name: relation for name, (_, relation) in owner.selected_sources.items()}
        except sqlglot.errors.OptimizeError:
            return None

    def declared_outputs(relation, ancestors: frozenset[int]) -> list[str] | None:
        if not isinstance(relation, Scope) or id(relation) in ancestors:
            return None
        select = relation.expression
        if not isinstance(select, exp.Select) or not select.selects:
            return None
        outputs = []
        for projection in select.selects:
            if not projection.is_star:
                outputs.append(projection.output_name if isinstance(projection, (exp.Alias, exp.Column)) else "")
                continue
            star = projection.this if isinstance(projection, exp.Column) else projection
            sources = selected_sources(relation)
            # Expand only plain wildcards over a known projection. EXCLUDE,
            # RENAME and REPLACE require their own column resolution.
            if not sources or any(star.args.values()):
                return None
            if isinstance(projection, exp.Column):
                source = sources.get(projection.table) if not projection.db and not projection.catalog else None
            else:
                source = next(iter(sources.values())) if len(sources) == 1 else None
            expanded = declared_outputs(source, ancestors | {id(relation)})
            if expanded is None:
                return None
            outputs.extend(expanded)
        # CTE and derived-table column lists override names by position.
        renamed = relation.outer_columns
        if len(renamed) > len(outputs):
            return None
        outputs[:len(renamed)] = renamed
        return outputs if all(outputs) else None

    sources = selected_sources(scope)
    if sources is None:
        return set(), False
    contracts = [declared_outputs(source, frozenset({id(scope)})) for source in sources.values()]
    return {name for contract in contracts if contract for name in contract}, all(item is not None for item in contracts)


def _source_clause(
    select: Any, key: str, input_columns: set[str], complete_inputs: bool,
) -> tuple[Any | None, list[str]]:
    """Resolve only bindings that survive removal of the SELECT projections."""
    clause = select.args.get(key)
    if clause is None:
        return None, []
    aliases: dict[str, list[Any]] = {}
    outputs: list[str] = []
    for item in select.expressions:
        identifier = item.args.get("alias") if isinstance(item, exp.Alias) else item.this if isinstance(item, exp.Column) else None
        if not isinstance(identifier, exp.Identifier):
            continue
        name = _identifier_identity(identifier)
        outputs.append(name)
        if isinstance(item, exp.Alias):
            aliases.setdefault(name, []).append(item.this)
    if not aliases:
        return clause, []

    unresolved: set[str] = set()
    wildcard_output = any(item.is_star for item in select.expressions)

    def rewrite(node):
        if not isinstance(node, exp.Column) or node.table or not isinstance(node.this, exp.Identifier):
            return node
        if node.find_ancestor(exp.Query) is not None:
            return node
        name = _identifier_identity(node.this)
        candidates = aliases.get(name)
        if not candidates:
            return node
        # A standalone ORDER BY name can bind to an output alias even when
        # the underlying table has a column with that same name.
        if key == "order":
            proven = isinstance(node.parent, exp.Ordered) and node.parent.parent is rewritten and outputs.count(name) == 1 and not wildcard_output
        else:
            if name in input_columns:
                return node
            proven = complete_inputs and len(candidates) == 1
        expression = candidates[0]
        if not proven or any(
            isinstance(child, (exp.Query, exp.Window, exp.AggFunc))
            or isinstance(child, exp.Column) and not child.table
            for child in expression.walk()
        ):
            unresolved.add(_render_sql(node))
            return node
        return exp.Paren(this=expression.copy())

    rewritten = clause.copy()
    return rewritten.transform(rewrite, copy=False), sorted(unresolved)


def _attach_driving_context(
    query: Any, scopes: list[dict[str, Any]], result: ParsedSqlDocument
) -> None:
    select = _top_level_select(query)
    if select is None:
        return
    result.driving_relation = _from_relation(select)
    result.driving_physical_table = None
    scope = next((item for item in scopes if not item.get("parent_scope_id")), None)
    while scope and scope["query_kind"] in {"union", "intersect", "except"}:
        scope = next((item for item in scopes if item.get("parent_scope_id") == scope["scope_id"]), None)
    by_id = {item["scope_id"]: item for item in scopes}
    visited = set()
    while scope and scope["query_kind"] == "select" and scope["scope_id"] not in visited:
        visited.add(scope["scope_id"])
        relations = scope["relations"]
        if not relations:
            break
        driver = relations[0]
        if not result.driving_relation:
            result.driving_relation = driver["relation_name"]
        if driver["identifier_parts"]:
            result.driving_physical_table = driver["relation_name"]
            break
        scope = by_id.get(driver.get("source_scope_id"))
    result.outer_relation_aliases = _scope_relations(select)[0]
    input_columns, complete_inputs = _source_input_columns(select)
    where, where_unresolved = _source_clause(select, "where", input_columns, complete_inputs)
    group, group_unresolved = _source_clause(select, "group", input_columns, complete_inputs)
    order, order_unresolved = _source_clause(select, "order", input_columns, complete_inputs)
    result.source_clause_diagnostics = [
        f"{clause}: {', '.join(names)}"
        for clause, names in (("WHERE", where_unresolved), ("GROUP BY", group_unresolved), ("ORDER BY", order_unresolved))
        if names
    ]
    if result.source_clause_diagnostics:
        # Preserve the whole query block so Snowflake can resolve its original bindings.
        result.source_query_sql = _render_sql(query)
    else:
        result.source_query_sql = _source_query_sql(query, select, where)
    result.outer_where_sql = _render_sql(where.this) if where is not None else None
    result.outer_group_by_sql = (
        ", ".join(_render_sql(item) for item in group.expressions)
        if group is not None and group.expressions
        else None
    )
    result.outer_order_by_sql = (
        ", ".join(_render_sql(item) for item in order.expressions)
        if order is not None and order.expressions
        else None
    )


def bind_upload_where(parsed: dict[str, Any], references: list[dict[str, Any]]) -> dict[str, Any]:
    """Bind outer WHERE aliases for the graph while retaining the authored query."""
    if not parsed.get("outer_where_sql") or not parsed.get("preview_sql"):
        return {}
    from app.core.upload_reference_status import identifier_parts
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
    from sqlglot.optimizer.scope import Scope, build_scope

    try:
        query = sqlglot.parse_one(parsed["preview_sql"], read="snowflake")
    except sqlglot.errors.ParseError:
        return {}
    if not isinstance(query, exp.Select) or query.args.get("where") is None:
        return {}
    working = normalize_identifiers(query.copy(), dialect="snowflake")
    scope = build_scope(working)
    if scope is None:
        return {}

    table_columns: dict[tuple[str, ...], set[str]] = {}
    for reference in references:
        names = reference.get("catalog_columns")
        if not names or reference.get("reference_role") != "source" or reference.get("catalog_status") != "available":
            continue
        for identifier in (reference.get("raw_identifier"), reference.get("resolved_fqn")):
            parts = identifier_parts(str(identifier or ""))
            if parts:
                table_columns[parts] = set(names)

    def output_count(source, key: str, seen: frozenset[int] = frozenset()) -> int | None:
        if not isinstance(source, Scope):
            columns = table_columns.get(identifier_parts(_qualified_table_name(source)))
            return int(key in columns) if columns is not None else None
        if id(source) in seen or not isinstance(source.expression, exp.Select):
            return None
        if source.outer_columns:
            return source.outer_columns.count(key)
        count = 0
        for item in source.expression.expressions:
            if not item.is_star:
                count += item.alias_or_name == key
                continue
            star = item.this if isinstance(item, exp.Column) else item
            if any(star.args.values()):
                return None
            inputs = ([source.selected_sources[item.table]] if isinstance(item, exp.Column) and item.table in source.selected_sources
                      else list(source.selected_sources.values()) if isinstance(item, exp.Star) else [])
            if not inputs:
                return None
            for _, child in inputs:
                child_count = output_count(child, key, seen | {id(source)})
                if child_count is None:
                    return None
                count += child_count
        return count

    where = working.args["where"].this
    projections: dict[str, list[Any]] = {}
    for item in working.expressions:
        if isinstance(item, exp.Alias):
            projections.setdefault(item.alias, []).append(item.this)
    # WHERE enrichment must not clear baseline GROUP BY / ORDER BY safeguards.
    diagnostics = []
    for diagnostic in parsed.get("source_clause_diagnostics") or []:
        if isinstance(diagnostic, str):
            clause, _, identifier = diagnostic.partition(": ")
            diagnostic = {"clause": clause, "identifier": identifier, "reason": "unproven_input"}
        if diagnostic.get("clause") != "WHERE":
            diagnostics.append(diagnostic)
    replacements = []
    # Reuse only expressions that can be safely evaluated again in WHERE.
    deterministic_functions = (exp.Coalesce, exp.Cast, exp.TryCast, exp.If, exp.Case,
                               exp.Upper, exp.Lower, exp.Trim, exp.Concat, exp.ConcatWs)
    for column in where.walk(prune=lambda node: isinstance(node, exp.Query)):
        if not isinstance(column, exp.Column) or column.table or column.name not in projections:
            continue
        key = column.name
        counts = {alias: output_count(source, key) for alias, (_, source) in scope.selected_sources.items()}
        known = sum(count for count in counts.values() if count is not None)
        choices = projections[key]
        reason = "ambiguous_input_column"
        if known <= 1 and any(count is None for count in counts.values()):
            reason = "input_columns_unavailable"
        elif known == 1:
            alias = next(alias for alias, count in counts.items() if count == 1)
            source_node = next(
                relation for relation in [working.args["from_"].this, *(join.this for join in working.args.get("joins", []))]
                if relation.alias_or_name == alias
            )
            identifier = source_node.args["alias"].this if source_node.args.get("alias") else source_node.this
            replacements.append((column, exp.Column(this=column.this.copy(), table=identifier.copy())))
            continue
        elif known == 0 and len(choices) == 1:
            expression = choices[0]
            if not any(isinstance(node, (exp.Query, exp.Window, exp.AggFunc)) or
                       (isinstance(node, exp.Func) and not isinstance(node, deterministic_functions)) or
                       (isinstance(node, exp.Column) and not node.table and node.name in projections)
                       for node in expression.walk()):
                replacements.append((column, exp.Paren(this=expression.copy())))
                continue
            reason = "unsupported_alias_expression"
        elif known == 0:
            reason = "duplicate_select_alias"
        diagnostics.append({"clause": "WHERE", "identifier": _render_sql(column), "reason": reason})
    if diagnostics:
        return {"source_clause_diagnostics": list({(item['clause'], item['identifier'], item['reason']): item for item in diagnostics}.values())}
    if not replacements:
        return {"source_clause_diagnostics": []}
    for old, new in replacements:
        old.replace(new)
    return {"source_clause_diagnostics": [], "bound_where_sql": _render_sql(working.args["where"].this),
            "source_query_sql": _source_query_sql(working, working, working.args["where"])}


def _source_query_sql(query: Any, select: Any, where: Any | None) -> str | None:
    """Render CTEs plus the outer FROM/JOIN/WHERE without target projections."""
    if select.args.get("from_") is None and select.args.get("from") is None:
        return None
    relation_query = select.copy()
    relation_query.set("expressions", [exp.Star()])
    relation_query.set("where", where.copy() if where is not None else None)
    for key in ("group", "having", "qualify", "order", "limit", "offset", "distinct"):
        relation_query.set(key, None)
    with_key = "with_" if "with_" in select.arg_types else "with"
    if relation_query.args.get(with_key) is None and query is not select:
        query_with = query.args.get(with_key)
        if query_with is not None:
            relation_query.set(with_key, query_with.copy())
    return _render_sql(relation_query)


def _oriented_key_pairs(
    on_clause: Any,
    *,
    right_alias: str,
    right_table: str,
    scope_aliases: dict[str, str],
) -> list[dict[str, str]]:
    """Return equality keys oriented as existing-relation -> joined-relation."""
    if on_clause is None:
        return []
    right_names = {
        value.upper()
        for value in (right_alias, right_table, right_table.rsplit(".", 1)[-1])
        if value
    }
    pairs: list[dict[str, str]] = []
    for equality in on_clause.find_all(exp.EQ):
        left_col, right_col = equality.this, equality.expression
        if not isinstance(left_col, exp.Column) or not isinstance(right_col, exp.Column):
            continue
        left_qualifier = str(left_col.table or "").upper()
        right_qualifier = str(right_col.table or "").upper()
        if left_qualifier in right_names and right_qualifier not in right_names:
            left_col, right_col = right_col, left_col
            left_qualifier, right_qualifier = right_qualifier, left_qualifier
        if right_qualifier not in right_names or left_qualifier in right_names:
            continue
        pairs.append(
            {
                "left_table": scope_aliases.get(left_qualifier, left_qualifier),
                "left_column": left_col.name,
                "right_table": right_table,
                "right_column": right_col.name,
            }
        )
    return pairs


def _extract_column_mapping(col_expr) -> ColumnMapping | None:
    """Extract a column mapping from a SELECT expression."""
    try:
        if isinstance(col_expr, exp.Star):
            return None
        alias = str(getattr(col_expr, "alias", "") or "") or None
        inner = col_expr.this if isinstance(col_expr, exp.Alias) else col_expr
        if isinstance(inner, exp.Star):
            return None

        columns = list(inner.find_all(exp.Column))
        if isinstance(inner, exp.Column) and not columns:
            columns = [inner]
        rendered = _render_sql(inner)
        source_columns = list(dict.fromkeys(_render_sql(column) for column in columns))

        if not columns:
            return ColumnMapping(
                source_table=None,
                source_column="",
                target_alias=alias,
                target_sql_name=col_expr.args['alias'].sql(dialect='snowflake') if isinstance(col_expr,exp.Alias) else None,
                transformation=None,
                source_columns=[],
                mapping_mode="constant",
                constant_value=rendered,
            )

        first = columns[0]
        direct = isinstance(inner, exp.Column)
        return ColumnMapping(
            source_table=str(first.table or "") or None,
            source_column=first.name,
            target_alias=alias or first.name,
            target_sql_name=col_expr.args['alias'].sql(dialect='snowflake') if isinstance(col_expr,exp.Alias) else first.this.sql(dialect='snowflake'),
            transformation=None if direct else rendered,
            source_columns=source_columns,
            mapping_mode="source",
        )
    except Exception:
        return None


def _stable_node_id(kind: str, value: Any) -> str:
    raw = json.dumps(
        value, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return f"{kind}:{hashlib.sha256(raw).hexdigest()[:24]}"


def _nearest_select(node: Any) -> Any | None:
    parent = getattr(node, "parent", None)
    while parent is not None:
        if isinstance(parent, exp.Select):
            return parent
        parent = getattr(parent, "parent", None)
    return None


def _scope_relations(select: Any) -> tuple[dict[str, str], list[str]]:
    aliases: dict[str, str] = {}
    ordered: list[str] = []
    for table in select.find_all(exp.Table):
        if _nearest_select(table) is not select:
            continue
        relation = _qualified_table_name(table)
        if not relation:
            continue
        ordered.append(relation)
        aliases[table.name.upper()] = relation
        alias = str(table.alias or "").strip()
        if alias:
            aliases[alias.upper()] = relation
    return aliases, list(dict.fromkeys(ordered))


def _grain_evidence(select: Any) -> list[str]:
    evidence: list[str] = []
    if bool(select.args.get("distinct")):
        evidence.append("DISTINCT changes or constrains output grain")
    if next(select.find_all(exp.Group), None) is not None:
        evidence.append("GROUP BY defines an aggregated output grain")
    if next(select.find_all(exp.AggFunc), None) is not None:
        evidence.append("Aggregate functions may change output grain")
    if next(select.find_all(exp.Qualify), None) is not None:
        evidence.append("QUALIFY filters windowed rows")
    if next(select.find_all(exp.Window), None) is not None:
        evidence.append("Window functions partition or rank rows")
    return evidence


def _derived_candidate_reasons(select: Any) -> list[str]:
    reasons: list[str] = []
    aliases, relations = _scope_relations(select)
    del aliases
    if len(relations) > 1 or next(select.find_all(exp.Join), None) is not None:
        reasons.append("combines multiple relations")
    if next(select.find_all(exp.Group), None) is not None or next(
        select.find_all(exp.AggFunc), None
    ) is not None:
        reasons.append("changes grain through aggregation")
    if next(select.find_all(exp.Qualify), None) is not None or next(
        select.find_all(exp.Window), None
    ) is not None:
        reasons.append("implements deduplication or windowed row selection")
    if bool(select.args.get("distinct")):
        reasons.append("enforces distinct output rows")
    if next(select.find_all(exp.Where), None) is not None:
        reasons.append("encodes correctness-critical reusable filtering")
    complex_outputs = sum(
        not isinstance(
            item.this if isinstance(item, exp.Alias) else item,
            (exp.Column, exp.Star),
        )
        for item in select.expressions
    )
    if complex_outputs >= 2:
        reasons.append("contains multiple reusable output transformations")
    return reasons


def _projection_outputs(select: Any, scope=None) -> list[dict[str, Any]]:
    aliases, relations = _scope_relations(select)
    if scope:
        for alias, (_, source) in scope.selected_sources.items():
            aliases.setdefault(alias.upper(), _qualified_table_name(source) if isinstance(source, exp.Table) else alias)
    outputs: list[dict[str, Any]] = []
    prior_outputs: dict[str, list[dict[str, Any]]] = {}
    for index, expression in enumerate(select.expressions):
        inner = expression.this if isinstance(expression, exp.Alias) else expression
        output_name = str(getattr(expression, "alias", "") or "")
        if not output_name and isinstance(inner, exp.Column):
            output_name = str(inner.name or "")
        if isinstance(inner, exp.Star) or (isinstance(inner, exp.Column) and inner.is_star):
            star_relation = (aliases.get(inner.table.upper(), "") if isinstance(inner, exp.Column)
                             else relations[0] if len(relations) == 1 else "")
            outputs.append(
                {
                    "name": "*",
                    "expression": "*",
                    "source_references": ([{"relation": star_relation, "column": "*", "reference": "*"}]
                                          if star_relation else []),
                    "unresolved_references": [] if star_relation else ["ambiguous_wildcard:*"],
                    "ordinal": index,
                }
            )
            continue
        references: list[dict[str, str]] = []
        unresolved: list[str] = []
        bound = inner.copy()
        bound_columns = list(bound.find_all(exp.Column))
        for column_index, column in enumerate(inner.find_all(exp.Column)):
            qualifier = str(column.table or "").strip().upper()
            binding_alias = str(column.table or "")
            if binding_alias and scope:
                identifier = column.args.get('table')
                key = identifier.name if identifier.args.get('quoted') else identifier.name.upper()
                matching_aliases = []
                for name, (node, _) in scope.selected_sources.items():
                    alias_node = node.args.get('alias')
                    alias_identifier = alias_node.this if alias_node else node.this
                    if isinstance(alias_identifier, exp.Identifier):
                        alias_key = alias_identifier.name if alias_identifier.args.get('quoted') else alias_identifier.name.upper()
                        if alias_key == key:
                            matching_aliases.append(name)
                if len(matching_aliases) == 1:
                    binding_alias = matching_aliases[0]
            relation = aliases.get(binding_alias.upper()) if qualifier and binding_alias else None
            key = column.name if column.this.args.get('quoted') else column.name.upper()
            if not relation and not qualifier and scope and len(scope.selected_sources) == 1 and key not in prior_outputs:
                binding_alias = next(iter(scope.selected_sources))
                relation = aliases.get(binding_alias.upper(), binding_alias)
            elif not relation and not qualifier and not scope and len(relations) == 1:
                relation = relations[0]
            if not relation and not qualifier and scope is not None:
                # Scope.selected_sources resolves nested/shadowed CTEs correctly.
                # Only explicit projected outputs provide positive ownership evidence.
                key = column.name if column.this.args.get('quoted') else column.name.upper()
                owners = []
                from sqlglot.optimizer.scope import Scope
                for alias, (_, source) in scope.selected_sources.items():
                    if not isinstance(source, Scope):
                        continue
                    identifiers = [item.args.get('alias') if isinstance(item, exp.Alias)
                        else item.this if isinstance(item, exp.Column) else None
                        for item in source.expression.selects]
                    keys = {identifier.name if identifier.args.get('quoted') else identifier.name.upper()
                            for identifier in identifiers if isinstance(identifier, exp.Identifier)}
                    if key in keys:
                        owners.append((alias, aliases.get(alias.upper(), alias)))
                if len(owners) == 1:
                    binding_alias, relation = owners[0]
            if not relation:
                earlier = prior_outputs.get(key, []) if not qualifier and _nearest_select(column) is select else []
                if len(earlier) == 1:
                    # Keep evidence from the prior expression. A physical input with
                    # the same name can still take precedence when its schema is unknown.
                    references.extend(earlier[0]["source_references"])
                    unresolved.extend(earlier[0]["unresolved_references"])
                unresolved.append(_render_sql(column))
                if earlier:
                    continue
            if binding_alias and not qualifier and _nearest_select(column) is select and scope:
                source_node = scope.selected_sources[binding_alias][0]
                table_alias = source_node.args.get('alias')
                identifier = table_alias.this if table_alias else source_node.this
                if isinstance(identifier, exp.Identifier):
                    bound_columns[column_index].set('table',identifier.copy())
            references.append(
                {
                    "relation": relation or qualifier,
                    "binding_alias": binding_alias,
                    "column_sql": column.this.sql(dialect="snowflake"),
                    "column": str(column.name or ""),
                    "reference": _render_sql(column),
                }
            )
        outputs.append(
            {
                "name": output_name or f"_EXPR_{index + 1}",
                "sql_name": (expression.args.get('alias') if isinstance(expression, exp.Alias) else inner.this if isinstance(inner, exp.Column) else exp.to_identifier(output_name or f"_EXPR_{index + 1}")).sql(dialect="snowflake"),
                "expression": _render_sql(inner),
                "bound_expression": _render_sql(bound),
                "source_references": references,
                "unresolved_references": unresolved,
                "ordinal": index,
            }
        )
        identifier = expression.args.get("alias")
        if isinstance(identifier, exp.Identifier):
            key = identifier.name if identifier.args.get("quoted") else identifier.name.upper()
            prior_outputs.setdefault(key, []).append(outputs[-1])
    return outputs


def _enrich_lineage_v3(
    *,
    stmt: Any,
    outer_select: Any,
    mappings: list[ColumnMapping],
    cte_definitions: list[CTEDefinition],
    result: ParsedSqlDocument,
) -> None:
    from sqlglot.optimizer.scope import traverse_scope
    scopes = {id(scope.expression):scope for scope in traverse_scope(stmt)}
    cte_nodes = list(stmt.find_all(exp.CTE))
    name_counts: dict[str, int] = {}
    for definition in cte_definitions:
        key = definition.name.upper()
        name_counts[key] = name_counts.get(key, 0) + 1
    definitions_by_name = {definition.name.upper(): definition for definition in cte_definitions
                           if name_counts[definition.name.upper()] == 1}
    output_cache: dict[int, list[dict[str, Any]]] = {}

    def scope_projection(scope):
        if scope is None:
            return []
        identity = id(scope.expression)
        if identity not in output_cache:
            output_cache[identity] = _projection_outputs(scope.expression, scope)
        return output_cache[identity]

    for cte, definition in zip(cte_nodes, cte_definitions):
        cte_select = _top_level_select(cte.this)
        if cte_select is None:
            continue
        definition.output_columns = scope_projection(scopes.get(id(cte_select)))
        definition.grain_evidence = _grain_evidence(cte_select)
        definition.derived_source_reasons = _derived_candidate_reasons(cte_select)
        definition.derived_source_candidate = bool(definition.derived_source_reasons)

    for consumer_name, definition in definitions_by_name.items():
        for dependency in definition.dependencies:
            dependency_definition = definitions_by_name.get(dependency.upper())
            if (
                dependency_definition is not None
                and consumer_name not in dependency_definition.downstream_consumers
            ):
                dependency_definition.downstream_consumers.append(consumer_name)
    outer_aliases, _ = _scope_relations(outer_select)
    for relation in set(outer_aliases.values()):
        dependency_definition = definitions_by_name.get(relation.upper())
        if (
            dependency_definition is not None
            and "FINAL_PROJECTION" not in dependency_definition.downstream_consumers
        ):
            dependency_definition.downstream_consumers.append("FINAL_PROJECTION")

    def identifier_key(sql):
        identifier = sqlglot.parse_one(sql, read='snowflake', into=exp.Identifier)
        return identifier.name if identifier.args.get('quoted') else identifier.name.upper()

    def resolve_scoped(scope, source, stack=()):
        from sqlglot.optimizer.scope import Scope
        alias = source.get('binding_alias')
        column = source.get('column_sql') or source['column']
        if not scope or not alias or alias not in scope.selected_sources:
            return [], [], [f"unresolved_column:{source.get('reference')}"]
        _, owner = scope.selected_sources[alias]
        if not isinstance(owner, Scope):
            leaf = f"{_qualified_table_name(owner)}.{column}"
            return [leaf], [{'kind':'physical_column','column':leaf}], []
        identity = (id(owner), identifier_key(column))
        if identity in stack:
            return [], [], [f"cyclic_lineage:{column}"]
        outputs = scope_projection(owner)
        matches = [output for output in outputs if output.get('sql_name') and identifier_key(output['sql_name']) == identity[1]]
        if not matches and isinstance(owner.expression, exp.Select):
            # A plain star over one source forwards the outer column name.
            # More than one source, or a star modifier, needs catalog evidence.
            expressions = owner.expression.expressions
            sources = owner.selected_sources
            if len(expressions) == 1 and len(sources) == 1:
                projection = expressions[0]
                star = projection.this if isinstance(projection, exp.Column) else projection
                source_alias, (source_node, _) = next(iter(sources.items()))
                alias_node = source_node.args.get("alias")
                source_identifier = alias_node.this if alias_node else source_node.this
                qualifier = projection.args.get("table") if isinstance(projection, exp.Column) else None
                qualifier_matches = qualifier is None or (
                    isinstance(source_identifier, exp.Identifier)
                    and identifier_key(source_identifier.sql(dialect="snowflake")) == identifier_key(qualifier.sql(dialect="snowflake"))
                )
                if isinstance(star, exp.Star) and not any(star.args.values()) and qualifier_matches:
                    leaves, path, unresolved = resolve_scoped(owner, {
                        "binding_alias": source_alias, "column_sql": column, "reference": f"{source_alias}.{column}",
                    }, (*stack, identity))
                    return leaves, [{"kind": "cte_output", "relation": alias, "column": column}, *path], unresolved
        if len(matches) != 1:
            return [], [], [f"unresolved_cte_output:{alias}.{column}"]
        output = matches[0]
        leaves, path, unresolved = [], [{'kind':'cte_output','relation':alias,'column':column,'expression':output['expression']}], list(output['unresolved_references'])
        for child in output['source_references']:
            child_leaves, child_path, child_unresolved = resolve_scoped(owner,child,(*stack,identity))
            leaves.extend(child_leaves); path.extend(child_path); unresolved.extend(child_unresolved)
        return list(dict.fromkeys(leaves)), path, list(dict.fromkeys(unresolved))

    outer_outputs = scope_projection(scopes.get(id(outer_select))) or _projection_outputs(outer_select)
    for mapping, output in zip(mappings, outer_outputs):
        leaves: list[str] = []
        lineage_path: list[dict[str, Any]] = [
            {
                "kind": "target_expression",
                "target_column": mapping.target_alias,
                "expression": output.get("expression"),
            }
        ]
        unresolved = list(output.get("unresolved_references") or [])
        for source in output.get("source_references") or []:
            child_leaves, child_path, child_unresolved = resolve_scoped(scopes.get(id(outer_select)),source)
            leaves.extend(child_leaves)
            lineage_path.extend(child_path)
            unresolved.extend(child_unresolved)
        mapping.bound_expression = output.get("bound_expression")
        mapping.physical_source_columns = list(dict.fromkeys(leaves))
        mapping.lineage_path = lineage_path
        mapping.unresolved_references = list(dict.fromkeys(unresolved))
        if mapping.unresolved_references:
            result.lineage_diagnostics.append(
                {
                    "target_column": mapping.target_alias,
                    "status": "partial",
                    "unresolved_references": mapping.unresolved_references,
                }
            )

    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}

    def node(kind: str, key: str, attributes: dict[str, Any]) -> str:
        node_id = f"{kind}:{key}"
        nodes.setdefault(
            node_id,
            {"id": node_id, "kind": kind, "attributes": attributes},
        )
        return node_id

    def edge(source: str, relation: str, target: str, attributes=None) -> None:
        edge_id = _stable_node_id(
            "edge", [source, relation, target, attributes or {}]
        )
        edges.setdefault(
            edge_id,
            {
                "id": edge_id,
                "source": source,
                "relation": relation,
                "target": target,
                "attributes": attributes or {},
            },
        )

    target_table = result.target_table or "UNRESOLVED_TARGET"
    target_table_node = node(
        "target_table", target_table.upper(), {"fqn": result.target_table}
    )
    for mapping in mappings:
        target_column = str(mapping.target_alias or "")
        target_node = node(
            "target_column",
            f"{target_table}.{target_column}".upper(),
            {"table": result.target_table, "column": target_column},
        )
        edge(target_table_node, "contains", target_node)
        mapping_node = node(
            "mapping",
            _stable_node_id(
                "mapping",
                [target_table, target_column, mapping.transformation, mapping.constant_value],
            ),
            {
                "target_column": target_column,
                "expression": mapping.transformation,
                "constant_value": mapping.constant_value,
            },
        )
        edge(mapping_node, "maps_to", target_node)
        if mapping.transformation:
            transformation_node = node(
                "transformation",
                _stable_node_id(
                    "transformation",
                    [target_table, target_column, mapping.transformation],
                ),
                {
                    "expression": mapping.transformation,
                    "provenance": "deterministic_sql_ast",
                },
            )
            edge(transformation_node, "implements", mapping_node)
        for path_item in mapping.lineage_path:
            if path_item.get("kind") != "cte_output":
                continue
            cte_output_node = node(
                "cte_output",
                (
                    f"{path_item.get('relation')}.{path_item.get('column')}"
                ).upper(),
                {
                    "cte": path_item.get("relation"),
                    "column": path_item.get("column"),
                    "expression": path_item.get("expression"),
                },
            )
            edge(cte_output_node, "feeds", mapping_node)
        for leaf in mapping.physical_source_columns:
            table_name, _, column_name = leaf.rpartition(".")
            table_node = node("physical_table", table_name.upper(), {"fqn": table_name})
            column_node = node(
                "physical_column", leaf.upper(), {"fqn": leaf}
            )
            edge(table_node, "contains", column_node)
            edge(column_node, "feeds", mapping_node)
        if mapping.constant_value is not None:
            binding_node = node(
                "value_binding",
                _stable_node_id("binding", mapping.constant_value),
                {"value": mapping.constant_value, "is_placeholder": str(mapping.constant_value).startswith("$")},
            )
            edge(binding_node, "feeds", mapping_node)

    for definition in cte_definitions:
        cte_node = node(
            "cte",
            definition.name.upper(),
            {
                "name": definition.name,
                "purpose": definition.purpose,
                "grain_evidence": definition.grain_evidence,
                "derived_source_candidate": definition.derived_source_candidate,
                "derived_source_reasons": definition.derived_source_reasons,
            },
        )
        for table_name in definition.tables_referenced:
            table_node = node(
                "physical_table", table_name.upper(), {"fqn": table_name}
            )
            edge(table_node, "feeds", cte_node)
        for dependency in definition.dependencies:
            dependency_node = node(
                "cte", dependency.upper(), {"name": dependency}
            )
            edge(dependency_node, "feeds", cte_node)
        for output in definition.output_columns:
            output_name = str(output.get("name") or "")
            output_node = node(
                "cte_output",
                f"{definition.name}.{output_name}".upper(),
                {
                    "cte": definition.name,
                    "column": output_name,
                    "expression": output.get("expression"),
                },
            )
            edge(cte_node, "produces", output_node)

    for join in result.join_patterns:
        join_node = node(
            "relationship",
            _stable_node_id("relationship", join.to_dict()),
            join.to_dict(),
        )
        for table_name in (join.left_table, join.right_table):
            if table_name:
                table_node = node(
                    "relation", table_name.upper(), {"name": table_name}
                )
                edge(table_node, "participates_in", join_node)

    for rule in result.business_rules:
        rule_node = node(
            "query_shaping_rule",
            _stable_node_id("rule", rule.to_dict()),
            {
                **rule.to_dict(),
                "provenance": "deterministic_sql_ast",
            },
        )
        edge(rule_node, "shapes", target_table_node)

    result.knowledge_graph = {
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
    }


def _detect_transformations(stmt, result: ParsedSqlDocument) -> None:
    """Detect common transformation patterns."""
    sql_str = _render_sql(stmt).upper()
    patterns = [
        ("CAST", "Type casting"),
        ("COALESCE", "Null handling"),
        ("TRIM", "Whitespace trimming"),
        ("UPPER", "Uppercase normalization"),
        ("LOWER", "Lowercase normalization"),
        ("CONCAT", "String concatenation"),
        ("LPAD", "Left padding"),
        ("RPAD", "Right padding"),
        ("DATEADD", "Date arithmetic"),
        ("DATEDIFF", "Date difference"),
        ("SPLIT_PART", "String splitting"),
        ("ROW_NUMBER", "Row numbering"),
        ("LAG", "Previous row access"),
        ("LEAD", "Next row access"),
        ("NVL", "Null value replacement"),
    ]
    for pattern, desc in patterns:
        if pattern in sql_str:
            result.transformations.append(f"{pattern}: {desc}")


def _parse_with_regex(sql_text: str) -> ParsedSqlDocument:
    """Fallback regex-based parser when sqlglot is unavailable."""
    result = ParsedSqlDocument()
    result.parse_warnings.append("Parsed with regex fallback (sqlglot unavailable)")

    upper = sql_text.upper()

    # Extract tables from FROM/JOIN clauses
    table_pattern = re.compile(
        r'\b(?:FROM|JOIN)\s+(\w+(?:\.\w+)*)\s*', re.IGNORECASE
    )
    for match in table_pattern.finditer(sql_text):
        table = match.group(1)
        if table.upper() not in ("SELECT", "WHERE", "ON", "AND", "OR"):
            if table not in result.source_tables:
                result.source_tables.append(table)

    # Extract aliases from SELECT
    alias_pattern = re.compile(
        r'\bas\s+(\w+)', re.IGNORECASE
    )
    for match in alias_pattern.finditer(sql_text):
        alias = match.group(1)
        if alias.upper() not in ("VARCHAR", "INTEGER", "DATE", "TIMESTAMP"):
            result.column_mappings.append(ColumnMapping(
                source_table=None,
                source_column="(regex match)",
                target_alias=alias,
            ))

    # Detect joins
    join_pattern = re.compile(
        r'(LEFT|RIGHT|INNER|FULL|CROSS)?\s*JOIN\s+(\w+)', re.IGNORECASE
    )
    for match in join_pattern.finditer(sql_text):
        result.join_patterns.append(JoinPattern(
            join_type=f"{match.group(1) or 'INNER'} JOIN",
            left_table="",
            right_table=match.group(2),
            condition="(regex parse)",
        ))

    _detect_transformations_regex(upper, result)
    return result


def _detect_transformations_regex(upper_sql: str, result: ParsedSqlDocument) -> None:
    patterns = [
        ("CAST(", "Type casting"),
        ("COALESCE(", "Null handling"),
        ("CASE WHEN", "Conditional logic"),
        ("TRIM(", "Whitespace trimming"),
        ("OVER(", "Window function"),
    ]
    for pattern, desc in patterns:
        if pattern in upper_sql:
            result.transformations.append(f"{pattern.rstrip('(')}: {desc}")
