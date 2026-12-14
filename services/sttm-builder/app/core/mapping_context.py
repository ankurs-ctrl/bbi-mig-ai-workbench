"""Readable mapping packets; the saved execution graph is never mutated."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import defaultdict
from typing import Any

from sqlglot import exp, parse_one
import yaml


def _name(value: Any) -> str:
    if isinstance(value, dict):
        return ".".join(str(value.get(key) or "") for key in ("database", "schema", "table")).upper()
    return str(value or "").replace('"', '').upper()


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _clean(child) for key, child in value.items() if child not in (None, "", [], {})}
    if isinstance(value, list):
        return [_clean(child) for child in value]
    return value


def _tokens(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(_tokens(child) for child in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_tokens(child) for child in value)) if value else set()
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(value or ""))
    return {token for token in re.findall(r"[A-Z0-9]+", text.upper())
            if len(token) > 2 and token not in {"THE", "FOR", "AND", "FROM", "COLUMN", "VALUE", "TARGET", "SOURCE"}}


def _targets(item: Any) -> set[str]:
    if not isinstance(item, dict):
        return set()
    found = set()
    for key, value in item.items():
        if key in {"target_column", "target_attribute"} and isinstance(value, str):
            found.add(_name(value).rsplit(".", 1)[-1])
        elif key == "target_columns" and isinstance(value, list):
            found.update(_name(column).rsplit(".", 1)[-1] for column in value)
        elif isinstance(value, dict):
            found.update(_targets(value))
    return found


def _recipe_dependencies(pattern: dict) -> dict:
    """Historical snapshots often attach every CTE to every target recipe."""
    recipe = pattern.get("mapping_recipe") or {}
    references = [str(value) for key in ("source_dependencies", "logical_source_dependencies", "source_columns")
                  for value in recipe.get(key) or []]
    expression = recipe.get("expression") or ""
    try:
        if expression:
            references.extend(column.sql(dialect="snowflake") for column in parse_one(expression, read="snowflake").find_all(exp.Column))
    except Exception:
        return pattern  # Unknown lineage is not proof of irrelevance.
    columns = {_name(reference).rsplit(".", 1)[-1] for reference in references}
    qualifiers = {_name(reference).rsplit(".", 1)[0] for reference in references if "." in reference}
    derived = pattern.get("derived_dependencies") or []
    selected = []
    pending = list(derived)
    while pending:
        progress = False
        for item in list(pending):
            name = _name(item.get("name") or item.get("alias"))
            outputs = {_name(value.get("name") or value.get("column_name")) if isinstance(value, dict) else _name(value)
                       for value in item.get("output_columns") or []}
            if name in qualifiers or outputs & columns:
                selected.append(item)
                pending.remove(item)
                progress = True
                try:
                    tree = parse_one(item.get("sql_text") or "", read="snowflake")
                    if tree:
                        qualifiers.update(_name(table.name) for table in tree.find_all(exp.Table))
                except Exception:
                    return pattern
        if not progress:
            break
    if derived and not selected and references:
        return pattern  # No resolvable CTE contract; retain uncertain evidence.
    projected = copy.deepcopy(pattern)
    projected["derived_dependencies"] = selected
    profile = projected.get("source_system_profile") or {}
    if isinstance(profile.get("source_columns"), list):
        profile["source_columns"] = [item for item in profile["source_columns"] if
            _name(item.get("physical_name") if isinstance(item, dict) else item).rsplit(".", 1)[-1] in columns]
    # Other target expressions are not population rules. Keep all filters,
    # windows and grain rules, even when historical applicability is uncertain.
    projected["query_shaping_dependencies"] = [item for item in projected.get("query_shaping_dependencies") or []
        if item.get("rule_type") != "case_expression" or (expression and item.get("sql_fragment") in expression)]
    return projected


def _project_native_view(model: dict, chosen: set[str]) -> None:
    native = model.get("semantic_view")
    if not isinstance(native, dict) or not native.get("yaml"):
        return
    try:
        document = yaml.safe_load(native["yaml"])
        if not isinstance(document, dict):
            return
        tables = []
        for table in document.get("tables") or []:
            item = copy.deepcopy(table)
            members = { _name(column.get("name")): column
                for key in ("dimensions", "time_dimensions", "facts", "metrics")
                for column in item.get(key) or [] if isinstance(column, dict) }
            required = set(chosen)
            # Filters and metrics can depend on logical facts/dimensions that
            # have different physical names. Follow expressions before pruning.
            expressions = [column.get("expr") for column in item.get("filters") or [] if isinstance(column, dict)]
            expressions.extend(column.get("expr") for name, column in members.items()
                               if name in required or _name(column.get("expr")) in required)
            complete = True
            seen: set[str] = set()
            while expressions:
                expression = expressions.pop()
                if not expression or expression in seen:
                    continue
                seen.add(expression)
                try:
                    tree = parse_one(expression, read="snowflake")
                    for reference in tree.find_all(exp.Column):
                        name = _name(reference.name)
                        if name not in required:
                            required.add(name)
                            if name in members:
                                expressions.append(members[name].get("expr"))
                except Exception:
                    complete = False
                    break
            for key in ("dimensions", "time_dimensions", "facts", "metrics"):
                if complete and isinstance(item.get(key), list):
                    item[key] = [column for column in item[key] if
                                 _name(column.get("name")) in required or _name(column.get("expr")) in required]
            tables.append(item)
        # YAML is the structured definition of the same native view. Do not send
        # its DDL serialization too; keep identity/hash for audit and hydration.
        model["semantic_view"] = {key: value for key, value in native.items() if key not in {"yaml", "ddl"}}
        model["semantic_view"]["definition"] = {**document, "tables": tables}
    except (yaml.YAMLError, TypeError, AttributeError):
        # Cannot establish equivalence: retain the original instead of guessing.
        return


def project_mapping_context(payload: dict[str, Any]) -> dict[str, Any]:
    """Select evidence first, then SQL/graph dependency closure; never clip prose."""
    result = copy.deepcopy(payload)
    context = result.get("context") or {}
    for key in ("routing_hint", "semantic_level_requested", "surface", "semantic_bundle_label"):
        context.pop(key, None)
    graph = context.get("relation_graph") or {}
    graph_hash = hashlib.sha256(json.dumps(graph, sort_keys=True, default=str).encode()).hexdigest()
    targets = {_name(item.get("target_attribute") or item.get("target_column")).rsplit(".", 1)[-1]
               for item in (result.get("data") or {}).get("attributes") or []}
    learning = context.get("learning_context") or {}
    selected_evidence = {}
    exclusion_counts = {}
    # Evidence with no explicit target is global until proven otherwise. Do not
    # discard a negative correction merely because it lacks a column-name match.
    for category, values in learning.items():
        if category in {"retrieval_diagnostics", "search_diagnostics", "source_candidates", "cache_status",
                        "retrieved_learning_ids", "retrieved_inference_ids", "retrieved_recommendation_ids",
                        "used_learning_ids", "used_inference_ids", "used_recommendation_ids",
                        "retrieval_explanations", "linked_mapping_precedents", "curated_relationships"}:
            continue
        if isinstance(values, list):
            relevant = [item for item in values if not _targets(item) or _targets(item) & targets]
            if category == "similar_mappings":
                relevant = [item for item in relevant if item.get("was_published") is True]
            if category == "target_mapping_patterns":
                relevant = [item for item in relevant if
                            (item.get("pattern") or {}).get("validation_status") in {"accepted", "validated", "published"}
                            and not (item.get("pattern") or {}).get("superseded_by")
                            and not (item.get("pattern") or {}).get("contradiction_count")
                            and ((item.get("pattern") or {}).get("provenance") or {}).get("evidence_class") not in
                            {"unvalidated_authored_sql", "unvalidated_authored_mapping_workbook"}]
            if category == "mapping_precedents":
                relevant = []
                for precedent in values:
                    item = copy.deepcopy(precedent)
                    item["mappings"] = [row for row in item.get("mappings") or [] if _targets(row) & targets]
                    if item["mappings"]:
                        # The parsed recipes/CTEs/joins contain the rule. Whole
                        # published SELECTs duplicate all other target expressions.
                        item.pop("raw_mapping_sql", None)
                        relevant.append(item)
            selected_evidence[category] = relevant
            exclusion_counts[category] = len(values) - len(relevant)
        else:
            selected_evidence[category] = values
    context["learning_context"] = selected_evidence
    # Repeated historical source graphs are evidence context, not separate rules.
    # Reference exact equal structured objects once; never equate similar SQL.
    evidence_contexts: dict[str, dict] = {}
    for candidate in selected_evidence.get("target_mapping_patterns") or []:
        pattern = _recipe_dependencies(candidate.get("pattern") or {})
        candidate["pattern"] = pattern
        shared = {key: pattern[key] for key in ("source_system_profile", "derived_dependencies",
                  "relationship_dependencies", "query_shaping_dependencies") if pattern.get(key)}
        if shared:
            identifier = "recipe_context_" + hashlib.sha256(json.dumps(shared, sort_keys=True, default=str).encode()).hexdigest()[:12]
            evidence_contexts[identifier] = shared
            for key in shared:
                pattern.pop(key)
            pattern["dependency_context_id"] = identifier
    if evidence_contexts:
        selected_evidence["recipe_dependency_contexts"] = evidence_contexts

    semantics = context.get("semantic_context") or []
    target_table = _name(context.get("target_table"))
    attributes: dict[str, dict[str, dict]] = defaultdict(dict)
    aliases: dict[str, set[str]] = defaultdict(set)
    for item in semantics:
        relation = _name(item.get("table"))
        model = item.get("semantic_model") or {}
        if not isinstance(model, dict):
            continue
        for attribute in model.get("attributes") or model.get("columns") or []:
            if isinstance(attribute, dict) and attribute.get("name"):
                attributes[relation][_name(attribute["name"])] = attribute
        aliases[relation].add(relation)
        aliases[relation.rsplit(".", 1)[-1]].add(relation)
    nodes = graph.get("nodes") or []
    node_relations = {}
    for node in nodes:
        relation = _name(node.get("table") or node.get("relation_id"))
        node_relations[node.get("relation_id")] = relation
        for key in (node.get("relation_id"), node.get("alias"), node.get("derived_source_id")):
            if key:
                aliases[_name(key)].add(relation)
        for item in semantics:
            model = item.get("semantic_model") or {}
            if node.get("derived_source_id") and isinstance(model, dict) and model.get("derived_source_id") == node.get("derived_source_id"):
                semantic_relation = _name(item.get("table"))
                aliases[_name(node.get("alias"))].add(semantic_relation)
                aliases[_name(node.get("relation_id"))].add(semantic_relation)
        for column in node.get("output_columns") or []:
            if isinstance(column, dict) and column.get("name"):
                attributes[relation].setdefault(_name(column["name"]), column)
    semantic_relations = {}
    for item in semantics:
        model = item.get("semantic_model") or {}
        if not isinstance(model, dict) or not model.get("derived_source_id"):
            continue
        matching = next((node for node in nodes if node.get("derived_source_id") == model["derived_source_id"]), None)
        if not matching:
            continue
        relation = _name(item.get("table"))
        graph_relation = node_relations.get(matching.get("relation_id"))
        semantic_relations[relation] = graph_relation
        for column in [*(model.get("output_columns") or []), *(model.get("column_semantics") or [])]:
            if isinstance(column, dict) and (column.get("name") or column.get("column_name")):
                name = _name(column.get("name") or column.get("column_name"))
                attributes[relation].setdefault(name, {}).update({"name": name, **column})
    aliases["SOURCE"].add(_name(context.get("driving_table")))
    selected: dict[str, set[str]] = defaultdict(set)
    unresolved: set[str] = set()

    def add_reference(reference: str, local_aliases: dict[str, set[str]] | None = None):
        parts = _name(reference).split(".")
        column = parts[-1]
        qualifier = ".".join(parts[:-1])
        owners = (local_aliases or {}).get(qualifier) or aliases.get(qualifier) or set()
        if not owners and qualifier:
            # Historical schema remapping is only candidate discovery; never
            # claim recipe equivalence from a matching table leaf.
            owners = aliases.get(qualifier.rsplit(".", 1)[-1]) or set()
        if not owners:
            owners = {relation for relation, columns in attributes.items()
                      if relation != target_table and column in columns}
        matched = False
        for relation in owners:
            if column == "*":
                selected[relation].update(attributes[relation])
                matched = True
            elif column in attributes[relation]:
                selected[relation].add(column)
                matched = True
        if not matched and reference:
            unresolved.add(reference)

    def expression_dependencies(text: str, *, authoritative: bool = False):
        if not text or text.upper() in {"DIRECT", "VALUE", "CUSTOM"}:
            return
        try:
            tree = parse_one(text, read="snowflake")
            local_aliases: dict[str, set[str]] = defaultdict(set)
            for table in tree.find_all(exp.Table):
                physical = _name(".".join(part.name for part in table.parts))
                owners = aliases.get(physical) or aliases.get(_name(table.name)) or set()
                local_aliases[_name(table.alias_or_name)].update(owners)
            for column in tree.find_all(exp.Column):
                add_reference(column.sql(dialect="snowflake"), local_aliases)
        except Exception:
            unresolved.add(("unparsed_expression:" if authoritative else "unparsed_precedent:") + hashlib.sha256(text.encode()).hexdigest()[:12])

    def visit(value: Any, *, authoritative: bool = False):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"source_dependencies", "source_columns", "source_attributes", "adapted_source_columns"}:
                    for reference in child if isinstance(child, list) else [child]:
                        if isinstance(reference, str):
                            add_reference(reference)
                elif key in {"expression", "preprocessing_rule", "rule_expression", "sql_text", "sql_fragment", "predicate", "additional_predicate", "sql_predicate", "filter_sql", "group_by_sql", "order_by_sql"} and isinstance(child, str):
                    expression_dependencies(child, authoritative=authoritative)
                else:
                    visit(child, authoritative=authoritative)
        elif isinstance(value, list):
            for child in value:
                visit(child, authoritative=authoritative)

    visit(selected_evidence)
    visit(result.get("data") or {}, authoritative=True)
    for target in targets:
        for reference in (learning.get("source_candidates") or {}).get(target, []):
            add_reference(reference)
    decision_columns = {relation: set(columns) for relation, columns in selected.items()}
    has_source_decision_evidence = any(
        columns for relation, columns in decision_columns.items()
        if relation != target_table
    )
    for edge in graph.get("edges") or []:
        for condition in edge.get("conditions") or []:
            for side in ("left", "right"):
                relation = node_relations.get(edge.get(f"{side}_relation_id"))
                column = condition.get(f"{side}_column")
                if relation and column:
                    add_reference(f"{relation}.{column}")
        expression_dependencies(str(edge.get("predicate") or edge.get("additional_predicate") or edge.get("sql_predicate") or ""), authoritative=True)
    for node in nodes:
        if node.get("sql_text"):
            expression_dependencies(node["sql_text"], authoritative=True)
    visit(graph.get("filters") or {}, authoritative=True)
    visit((context.get("workspace_context") or {}).get("filters") or {}, authoritative=True)
    for clause in (graph.get("query_modifiers") or {}).values():
        if isinstance(clause, str):
            expression_dependencies(re.sub(r"^(?:HAVING|QUALIFY|LIMIT|OFFSET)\s+", "", clause, flags=re.I), authoritative=True)
    # Structural columns carry business semantics too (code versus label,
    # deduplication preference, null treatment). Names alone are not coverage.
    for relation, columns in selected.items():
        decision_columns.setdefault(relation, set()).update(columns)
    # A selected derived source is already a curated source surface. Its output
    # meanings must survive before candidate selection, including nonlexical rules.
    for relation in semantic_relations:
        selected[relation].update(attributes[relation])
        decision_columns.setdefault(relation, set()).update(attributes[relation])

    # Full target meanings drive lexical discovery too (not only column names).
    # Search supplements rather than replacing this deterministic evidence.
    query_tokens = set().union(*(_tokens(target) | _tokens({key: attributes[target_table].get(target, {}).get(key) for key in
        ("business_meaning", "summary", "description", "synonyms", "semantic_role")}) for target in targets)) if targets else set()
    scored_candidates = []
    for relation, columns in attributes.items():
        if relation == target_table:
            selected[relation].update(targets)
            continue
        for name, attribute in columns.items():
            meaning = {key: attribute.get(key) for key in ("name", "business_meaning", "summary", "description", "semantic_role", "synonyms")}
            score = len(query_tokens & _tokens(meaning))
            if score:
                scored_candidates.append((score, relation, name))
    if scored_candidates:
        for score, relation, name in scored_candidates:
            if score > 0:
                selected[relation].add(name)
                decision_columns.setdefault(relation, set()).add(name)
    if not has_source_decision_evidence and not scored_candidates:
        # No discovery signal is not proof that no source exists. Expand full
        # meanings automatically rather than guessing from a name-only catalog.
        for relation, columns in attributes.items():
            if relation != target_table:
                selected[relation].update(columns)
                decision_columns[relation] = set(columns)
    # When resolution is ambiguous, preserve full meanings for all possible
    # owners instead of guessing. Unparsed expressions conservatively broaden.
    broaden_all = any(value.startswith("unparsed_expression:") for value in unresolved)
    if broaden_all:
        for relation in attributes:
            if relation != target_table:
                selected[relation].update(attributes[relation])
    for relation, graph_relation in semantic_relations.items():
        selected[relation].update(selected[graph_relation])
        decision_columns.setdefault(relation, set()).update(decision_columns.get(graph_relation, set()))

    inventories = {}
    required_semantics = []
    shared_relationships: dict[str, Any] = {}
    selected_pairs = {frozenset((node_relations.get(edge.get("left_relation_id")),
                                 node_relations.get(edge.get("right_relation_id"))))
                      for edge in graph.get("edges") or []}

    def factor_relationships(value, owner):
        if isinstance(value, list):
            return [projected for item in value if (projected := factor_relationships(item, owner))]
        if isinstance(value, dict):
            if any(key in value for key in ("left_table", "right_table", "references_table", "left_relation_id", "column_mappings")):
                other = _name(value) if value.get("table") else _name(value.get("references_table"))
                left = _name(value.get("left_table")) or owner
                right = _name(value.get("right_table")) or other
                if left and right and frozenset((left, right)) not in selected_pairs:
                    return None  # Unselected relationship proposals do not govern this prepared plan.
                identifier = "relationship_" + hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]
                shared_relationships[identifier] = value
                return {"relationship_context_id": identifier}
            return {key: factor_relationships(child, owner) for key, child in value.items()}
        return value

    for item in semantics:
        relation = _name(item.get("table"))
        model = item.get("semantic_model")
        if not isinstance(model, dict):
            continue
        semantic_names = selected[relation] if relation == target_table or broaden_all else decision_columns.get(relation, set())
        required_semantics.append({"table": copy.deepcopy(item.get("table")), "semantic_model": {
            "attributes": [copy.deepcopy(attributes[relation][name]) for name in sorted(semantic_names) if name in attributes[relation]],
        }})
        inventories[relation] = {"included_columns": sorted(semantic_names),
                                 "other_columns": sorted(set(attributes[relation]) - semantic_names)}
        # One complete canonical semantic record for each selected column.
        model["attributes"] = [attributes[relation][name] for name in sorted(semantic_names) if name in attributes[relation]]
        for attribute in model["attributes"]:
            if attribute.get("summary") == attribute.get("business_meaning"):
                attribute.pop("summary", None)
            if attribute.get("description") == attribute.get("business_meaning"):
                attribute.pop("description", None)
        model.pop("columns", None)
        model.pop("column_catalog", None)
        pk_detection = model.get("pk_detection")
        if isinstance(pk_detection, dict):
            model["key_contract"] = {key: value for key, value in pk_detection.items() if key not in
                                     {"samples", "sample_values", "row_count", "duration_ms", "request_id"}}
            eliminated = model["key_contract"].get("eliminated_candidates")
            if isinstance(eliminated, list):
                groups = {}
                for candidate in eliminated:
                    details = {key: value for key, value in candidate.items() if key != "column"}
                    signature = json.dumps(details, sort_keys=True)
                    groups.setdefault(signature, {**details, "columns": []})["columns"].append(candidate.get("column"))
                model["key_contract"]["eliminated_candidates"] = list(groups.values())
        for key in ("selected_ui_relationships", "upstream_hash", "source_dependency_hash",
                    "generated_by_request_id", "projection_profile", "projection_source", "preview_columns",
                    "selected_columns_by_table", "pk_detection", "semantic_level", "table_role_hint"):
            model.pop(key, None)
        if model.get("relationships"):
            model["relationships"] = factor_relationships(model["relationships"], relation)
        _project_native_view(model, semantic_names)
        for key in ("output_columns", "column_semantics"):
            if isinstance(model.get(key), list):
                model[key] = [column for column in model[key] if not isinstance(column, dict) or
                              _name(column.get("name") or column.get("column_name")) in selected[relation]]
        matching = next((node for node in nodes if node_relations.get(node.get("relation_id")) == relation or
                         node.get("derived_source_id") == model.get("derived_source_id") and model.get("derived_source_id")), None)
        if matching and model.get("sql_text") == matching.get("sql_text"):
            model.pop("sql_text", None)
        if matching:
            for key in ("grain", "keys", "purpose", "description", "column_semantics"):
                if model.get(key) is not None and model.get(key) == matching.get(key):
                    matching.pop(key, None)
            for key in ("source_tables", "base_source_tables", "driving_table"):
                owner_key = key if key != "base_source_tables" else "source_tables"
                if model.get(key) and model.get(key) == context.get(owner_key):
                    model[key] = {"context_field": owner_key}
            if model.get("source_tables") == model.get("base_source_tables"):
                model.pop("base_source_tables", None)
        registry = model.get("semantic_registry")
        if isinstance(registry, dict):
            model["semantic_registry"] = {key: registry[key] for key in ("view_id", "version", "version_id", "source") if key in registry}
    # Graph outputs remain a complete legal namespace. Detailed column meanings
    # are carried once above. Edges, CTE SQL, grain, filters and bindings stay exact.
    for node in nodes:
        relation = node_relations.get(node.get("relation_id"))
        node.pop("dependency_hash", None)  # Full original graph fingerprint is in the packet audit.
        # Keep the complete established output_columns contract. A separate list
        # of legal names was misread by the live agent as unavailable columns.
        node["output_columns"] = [{key: column[key] for key in ("name", "data_type", "nullable", "is_primary_key", "is_foreign_key") if key in column}
                                  if isinstance(column, dict) else column for column in node.get("output_columns") or []]
        if str(node.get("kind") or "").upper() == "PHYSICAL_TABLE":
            types = [column.get("data_type") for column in node["output_columns"] if isinstance(column, dict) and column.get("data_type")]
            if types:
                common = max(dict.fromkeys(types), key=types.count)
                node["output_column_default_type"] = common
                for column in node["output_columns"]:
                    if isinstance(column, dict) and column.get("data_type") == common:
                        column.pop("data_type")
    context.pop("execution_context", None)  # echoed learning and graph material
    context.pop("datahub_context", None)
    workspace = context.get("workspace_context") or {}
    context["workspace_context"] = {key: workspace[key] for key in ("mapping_intent", "filters", "project_context") if key in workspace}
    for key in list(context["workspace_context"]):
        if context["workspace_context"][key] == graph.get(key) or context["workspace_context"][key] == context.get(key):
            context["workspace_context"].pop(key)
    context.pop("selected_columns_by_table", None)  # graph outputs retain the full namespace
    context["context_selection"] = {
        "version": "dependency-v1", "prepared_graph_hash": graph_hash,
        "unresolved_dependencies": sorted(unresolved), "broadening_applied": broaden_all,
        "semantic_coverage": inventories,
        "excluded_evidence_counts": exclusion_counts,
        "policy": "Prepared graph is authoritative. Every join/filter/CTE remains in effect; structural column contracts are in the graph, full meanings for decision candidates in semantic_context. Missing candidate evidence is not permission to redesign joins, filters or grain. Historical SQL is precedent, not executable current-source SQL. Resolve *_context_id and semantic_record_id using the accompanying dictionaries.",
    }
    # Source preparation may attach the same complete plan prose to every CTE.
    # Keep that prose once with explicit ownership, not arbitrary text truncation.
    shared_notes: dict[str, dict] = {}
    for item in semantics:
        model = item.get("semantic_model") or {}
        if not isinstance(model, dict):
            continue
        for key in ("description", "purpose", "business_context", "domain_summary"):
            text = model.get(key)
            if not isinstance(text, str) or len(text) < 500:
                continue
            identifier = "note_" + hashlib.sha256(text.encode()).hexdigest()[:12]
            shared_notes[identifier] = {"text": text}
            model[key] = {"context_note_id": identifier}
    if shared_notes:
        context["context_notes"] = shared_notes
    if shared_relationships:
        context["relationship_contexts"] = shared_relationships
    from app.core.agent_payload_budget import _factor_selected_graph_context
    _factor_selected_graph_context(context)
    shared_attributes = {}
    for item in semantics:
        for attribute in (item.get("semantic_model") or {}).get("attributes") or []:
            text = json.dumps(attribute, sort_keys=True, default=str)
            identifier = "column_semantics_" + hashlib.sha256(text.encode()).hexdigest()[:12]
            shared_attributes.setdefault(identifier, {"value": attribute, "owners": []})["owners"].append(item)
    records = {}
    for identifier, entry in shared_attributes.items():
        if len(entry["owners"]) < 2:
            continue
        records[identifier] = copy.deepcopy(entry["value"])
        for item in entry["owners"]:
            item["semantic_model"]["attributes"] = [
                {"name": attribute.get("name"), "semantic_record_id": identifier}
                if attribute == entry["value"] else attribute for attribute in item["semantic_model"]["attributes"]]
    if records:
        context["column_semantic_records"] = records
    # Column output facts/lineage merged into attributes above need not be
    # serialized a second time under the CTE semantic model.
    for item in semantics:
        model = item.get("semantic_model") or {}
        if model.get("derived_source_id"):
            model.pop("output_columns", None)
            model.pop("column_semantics", None)
    # Exact repeated lists keep ordinary JSON records with descriptive references.
    shared_lists = {}
    locations = []

    def collect_lists(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"base_relation_ids", "source_tables", "base_source_tables", "source_columns"} and isinstance(child, list) and len(json.dumps(child)) > 150:
                    encoded = json.dumps(child, sort_keys=True, default=str)
                    identifier = "source_scope_" + hashlib.sha256(encoded.encode()).hexdigest()[:12]
                    shared_lists.setdefault(identifier, {"value": child, "count": 0})["count"] += 1
                    locations.append((value, key, identifier))
                else:
                    collect_lists(child)
        elif isinstance(value, list):
            for child in value:
                collect_lists(child)

    collect_lists(context)
    kept_lists = {key: item["value"] for key, item in shared_lists.items() if item["count"] > 1}
    for parent, key, identifier in locations:
        if identifier in kept_lists:
            parent[key] = {"source_scope_id": identifier}
    if kept_lists:
        context["source_scopes"] = kept_lists
    key_contracts = {}
    for item in semantics:
        model = item.get("semantic_model") or {}
        contract = model.get("key_contract")
        if contract:
            identifier = "key_contract_" + hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()[:12]
            key_contracts[identifier] = contract
            model["key_contract"] = {"key_contract_id": identifier}
    if key_contracts:
        context["key_contracts"] = key_contracts
    # Bindings repeat attribute identity, placeholder and resolved value. Preserve
    # the representation, but factor common metadata using explicit defaults.
    bindings = graph.get("value_bindings") or []
    if bindings:
        defaults = {key: bindings[0][key] for key in ("data_type", "is_placeholder", "allow_project_specific_value", "resolution_status")
                    if key in bindings[0] and all(binding.get(key) == bindings[0][key] for binding in bindings)}
        if defaults:
            graph["value_binding_defaults"] = defaults
            for binding in bindings:
                for key in defaults:
                    binding.pop(key, None)
    # Descriptive summaries of other relations aid discovery, but do not belong
    # in each target decision once candidate selection has finished. Their grain,
    # keys, joins, filters, instructions and complete output namespace remain.
    for item in semantics:
        relation = _name(item.get("table"))
        model = item.get("semantic_model") or {}
        if relation != target_table and not model.get("attributes"):
            model["context_role"] = "structural_relation; detailed meanings not selected for this decision"
    cleaned = _clean(result)
    # Enforce selected decision evidence at the serialization boundary. A name
    # surviving without its meaning/type/lineage is not a complete projection.
    from app.core.context_audit import payload_audit
    from app.core.exceptions import AppValidationError
    coverage = payload_audit(
        {"context": {"semantic_context": required_semantics}},
        json.dumps(cleaned, default=str),
    )["semantic_field_coverage"]
    missing = [item for item in coverage if item["missing_or_changed_fields"] or not item["sent"]]
    if missing:
        raise AppValidationError(
            message="Selected mapping context is incomplete. Re-prepare the mapping before Auto-map.",
            details=[{"field": item["identity"], "message": "Missing or changed semantic fields: "
                      + ", ".join(item["missing_or_changed_fields"])} for item in missing],
        )
    return cleaned