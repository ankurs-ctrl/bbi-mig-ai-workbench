"""Inherit proven pass-through meanings without inventing computed semantics."""
from __future__ import annotations

import copy
from typing import Any

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import Scope, build_scope

from app.core.upload_reference_status import identifier_parts, qualified_identifier
from app.schema.derived_source import DerivedSourceRecord

_MEANING_FIELDS = {
    "business_meaning", "description", "summary", "synonyms", "semantic_role",
    "data_type", "max_length", "length", "format", "unit", "code_system",
    "null_behavior", "value_mapping", "value_mappings", "allowed_values",
}


def _name(identifier: exp.Expression) -> str:
    return identifier.name if identifier.args.get("quoted") else identifier.name.upper()


def inherit_derived_semantics(records: list[DerivedSourceRecord], physical_records: list[dict[str, Any]]) -> list[DerivedSourceRecord]:
    physical: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for record in physical_records:
        key = tuple(str(record.get(field) or "") for field in ("database", "schema_name", "table_name"))
        model = record.get("semantic_model") or {}
        attributes = model.get("attributes") or []
        if isinstance(attributes, list):
            physical[key] = [dict(attribute) for attribute in attributes if isinstance(attribute, dict) and attribute.get("name")]
    by_id = {record.derived_source_id: record for record in records}
    resolved: dict[str, DerivedSourceRecord] = {}
    visiting: set[str] = set()

    def enrich(record: DerivedSourceRecord) -> DerivedSourceRecord:
        if record.derived_source_id in resolved:
            return resolved[record.derived_source_id]
        if record.derived_source_id in visiting:
            raise ValueError(f"Cyclic CTE semantic dependency: {record.derived_source_id}")
        visiting.add(record.derived_source_id)
        parents = [enrich(by_id[parent]) for parent in record.parent_derived_source_ids if parent in by_id]
        external: dict[tuple[str, ...], list[dict[str, Any]]] = dict(physical)
        for parent in parents:
            key = identifier_parts(parent.derived_source_name)
            if key in external:
                raise ValueError(f"Ambiguous parent CTE name: {parent.derived_source_name}")
            external[key] = copy.deepcopy(parent.column_semantics or parent.output_columns)
        notes: list[str] = []
        root = build_scope(parse_one(record.sql_text, read="snowflake"))
        scope_cache: dict[int, list[dict[str, Any]]] = {}
        scope_visiting: set[int] = set()

        def source_columns(source: exp.Table | Scope) -> list[dict[str, Any]]:
            if isinstance(source, Scope):
                return outputs(source)
            parts = tuple(_name(part) for part in source.parts)
            matches = [key for key in external if len(key) >= len(parts) and key[-len(parts):] == parts]
            if len(matches) != 1:
                notes.append(f"Unresolved semantic source: {source.sql(dialect='snowflake')}")
                return []
            identity = qualified_identifier(matches[0])
            return [{**copy.deepcopy(column), "source_columns": column.get("source_columns") or [f"{identity}.{column['name']}"]}
                    for column in external[matches[0]]]

        def outputs(scope: Scope) -> list[dict[str, Any]]:
            if id(scope) in scope_cache:
                return scope_cache[id(scope)]
            if id(scope) in scope_visiting:
                notes.append("Recursive output lineage requires review")
                return []
            scope_visiting.add(id(scope))
            if not isinstance(scope.expression, exp.Select):
                notes.append("Set-operation output meanings require branch equivalence review")
                scope_visiting.remove(id(scope))
                return []
            sources = {alias: source_columns(source) for alias, (_, source) in scope.selected_sources.items()}

            def candidates(column: exp.Column) -> list[dict[str, Any]]:
                qualifier = column.args.get("table")
                owners = [values for alias, values in sources.items()
                          if qualifier is None or (alias == qualifier.name if qualifier.args.get("quoted") else alias.upper() == qualifier.name.upper())]
                column_name = _name(column.this)
                return [item for values in owners for item in values
                        if str(item.get("name")) == column_name]

            result: list[dict[str, Any]] = []
            for expression in scope.expression.expressions:
                inner = expression.this if isinstance(expression, exp.Alias) else expression
                star = inner.this if isinstance(inner, exp.Column) and inner.is_star else inner if isinstance(inner, exp.Star) else None
                if star is not None:
                    if any(star.args.values()):
                        notes.append("Wildcard EXCLUDE/REPLACE/RENAME requires explicit output lineage")
                        continue
                    qualifier = inner.table if isinstance(inner, exp.Column) else None
                    for alias, columns in sources.items():
                        if qualifier and alias != qualifier:
                            continue
                        for column in columns:
                            result.append({**{key: copy.deepcopy(value) for key, value in column.items() if key in _MEANING_FIELDS},
                                "name": column["name"], "source_columns": column.get("source_columns") or [],
                                "business_meaning_status": "inherited" if any(column.get(key) for key in ("business_meaning", "description", "summary"))
                                and column.get("business_meaning_status") not in {"fallback", "unknown"} else "unknown",
                                "semantic_source": "verified_sql_passthrough", "expression": f"{alias}.{column['name']}"})
                    continue
                output_name = _name(expression.args["alias"]) if isinstance(expression, exp.Alias) else _name(inner.this) if isinstance(inner, exp.Column) else expression.alias_or_name
                matches = candidates(inner) if isinstance(inner, exp.Column) else []
                meaning = matches[0] if len(matches) == 1 else {}
                lineage: list[str] = []
                for column in inner.find_all(exp.Column):
                    for candidate in candidates(column):
                        lineage.extend(candidate.get("source_columns") or [])
                inherited = bool(meaning) and meaning.get("business_meaning_status") not in {"fallback", "unknown"}
                result.append({**({key: copy.deepcopy(value) for key, value in meaning.items() if key in _MEANING_FIELDS} if inherited else {}),
                    "name": output_name, "expression": inner.sql(dialect="snowflake"),
                    "source_columns": sorted(set(lineage)),
                    "business_meaning_status": "inherited" if inherited and any(meaning.get(key) for key in ("business_meaning", "description", "summary")) else "unknown",
                    "semantic_source": "verified_sql_passthrough" if inherited else "sql_expression_only"})
            if scope.outer_columns:
                if len(scope.outer_columns) == len(result):
                    result = [{**item, "name": name} for item, name in zip(result, scope.outer_columns)]
                else:
                    notes.append("Declared CTE output names do not match the resolved projection")
            scope_visiting.remove(id(scope))
            scope_cache[id(scope)] = result
            return result

        inferred = outputs(root) if root is not None else []
        by_name = {str(item.get("name")): item for item in inferred}
        if len(by_name) != len(inferred):
            notes.append("Duplicate output names prevent unambiguous semantic binding")
            by_name = {}
        declared = {str(item.get("name") or item.get("column_name")): item for item in record.column_semantics}
        inventory = record.output_columns or [{"name": item["name"], "data_type": item.get("data_type")} for item in inferred]
        semantics = []
        for output in inventory:
            name = str(output.get("name") or output.get("column_name"))
            inherited = by_name.get(name, {})
            supplied = declared.get(name, {})
            has_declared = supplied.get("business_meaning_status") not in {"fallback", "unknown"} and any(supplied.get(key) for key in ("business_meaning", "description", "summary"))
            item = {**inherited, **(supplied if has_declared else {}), "name": name,
                    "data_type": output.get("data_type") or inherited.get("data_type") or supplied.get("data_type")}
            if has_declared:
                item.setdefault("business_meaning_status", "declared")
                item.setdefault("semantic_source", "workspace_declared")
            else:
                item.setdefault("business_meaning_status", "unknown")
            semantics.append(item)
        projection = copy.deepcopy(record.semantic_projection)
        issues = list(notes)
        for field, label in (("purpose", "purpose"), ("business_description", "business description"), ("grain", "row grain")):
            if not getattr(record, field):
                issues.append(f"{label} is missing")
        if not record.keys:
            issues.append("business keys are missing")
        if not inventory:
            issues.append("output inventory is unresolved")
        missing_meanings = sum(item.get("business_meaning_status") not in {"declared", "inherited"} for item in semantics)
        if missing_meanings:
            issues.append(f"{missing_meanings} output column(s) lack declared or inherited business meaning")
        if any(not item.get("data_type") for item in semantics):
            issues.append("one or more output data types are unresolved")
        quality = "incomplete" if issues else "complete"
        projection.update({"output_columns": inventory, "column_semantics": semantics,
            "lineage_diagnostics": sorted(set(notes)), "sql_text": record.sql_text,
            "query_scope": record.query_scope, "definition_sql": record.definition_sql,
            "semantic_quality": quality, "semantic_coverage_issues": sorted(set(issues))})
        result = record.model_copy(update={"output_columns": inventory, "column_semantics": semantics,
            "semantic_projection": projection, "semantic_quality": quality})
        visiting.remove(record.derived_source_id)
        resolved[record.derived_source_id] = result
        return result

    return [enrich(record) for record in records]