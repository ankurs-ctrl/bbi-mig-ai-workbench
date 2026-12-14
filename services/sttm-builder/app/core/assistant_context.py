"""Per-turn assistant projection; saved workspace and proposals remain unchanged."""

from copy import deepcopy
import re
from typing import Any

from sqlglot import exp, parse_one

from app.core.agent_payload_budget import _factor_repeated_context_values


def explains_recorded_outcome(intent: str, message: str, outcome: Any) -> bool:
    return (intent == "CHAT" and isinstance(outcome, dict)
            and bool(re.search(r"\b(why|explain|issue|reason)\b", message.lower()))
            and bool(re.search(r"unmapped|not mapped|unresolved|auto.?map|mapping", message.lower()))
            and not re.search(r"\b(generate|change|apply|create|transform|fix)\b", message.lower()))


def _scope_transform_semantics(payload: dict[str, Any]) -> None:
    """Select bound input semantics; retain the entire executable population graph.

    This is rule generation for an existing binding, not source discovery.
    Unknown lineage conservatively leaves the complete semantic context intact.
    """
    context = payload.get("context") or {}
    nodes = (context.get("relation_graph") or {}).get("nodes") or []
    semantics = context.get("semantic_context") or []

    def identity(value):
        if isinstance(value, dict):
            value = ".".join(str(value.get(key) or "") for key in ("database", "schema", "table"))
        return str(value or "").replace('"', '').upper()

    aliases: dict[str, set[int]] = {}
    for index, node in enumerate(nodes):
        names = [node.get(key) for key in ("relation_id", "alias", "derived_source_id")]
        if node.get("table"):
            names += [identity(node["table"]), node["table"].get("table")]
        for name in names:
            if name:
                aliases.setdefault(identity(name), set()).add(index)
    selected: set[int] = set()

    def add_relation(name):
        matches = aliases.get(identity(name))
        if not matches or len(matches) != 1 or '"' in str(name):
            raise ValueError("Unresolved transformation dependency")
        selected.update(matches)

    try:
        attributes = (payload.get("data") or {}).get("attributes") or []
        for attribute in attributes:
            mapping = attribute.get("selected_mapping") or {}
            references = [*(mapping.get("source_attributes") or []), *(mapping.get("source_dependencies") or [])]
            for reference in references:
                if not isinstance(reference, str) or "." not in reference:
                    raise ValueError("Unresolved source binding")
                add_relation(reference.rsplit(".", 1)[0])
            for reference in attribute.get("source_mappings") or []:
                add_relation(reference.get("table") or reference)
            expression = mapping.get("expression")
            if expression:
                for column in parse_one(expression, read="snowflake").find_all(exp.Column):
                    if column.table:
                        add_relation(".".join(part.name for part in column.parts[:-1]))
                    else:
                        raise ValueError("Unqualified transformation dependency")
            if not references and not expression and mapping.get("mapping_mode") not in {"constant", "attribute"}:
                return
        visited: set[int] = set()
        while selected - visited:
            index = next(iter(selected - visited))
            visited.add(index)
            node = nodes[index]
            for parent in [*(node.get("parent_relation_ids") or []), *(node.get("base_relation_ids") or [])]:
                add_relation(parent)
            if node.get("sql_text"):
                tree = parse_one(node["sql_text"], read="snowflake")
                local_ctes = {identity(cte.alias_or_name) for cte in tree.find_all(exp.CTE)}
                for table in tree.find_all(exp.Table):
                    if not table.db and identity(table.name) in local_ctes:
                        continue
                    add_relation(".".join(part.name for part in table.parts))
    except Exception:
        return
    names = {name for name, owners in aliases.items() if owners & selected}
    target = identity(context.get("target_table"))
    kept = [item for item in semantics if identity(item.get("table")) == target
            or identity(item.get("table")) in names
            or identity((item.get("semantic_model") or {}).get("derived_source_id")) in names]
    if not kept:
        return
    context["semantic_context"] = kept
    context["transformation_scope"] = {
        "policy": "Generate only for the selected existing bindings. Full graph/CTE SQL, population rules and project values remain authoritative. Semantic detail covers bound inputs and their upstream closure; ask for additional context before changing source bindings.",
        "input_relation_ids": [nodes[index].get("relation_id") for index in sorted(selected)],
        "other_semantic_assets": [item.get("table") for item in semantics if item not in kept],
    }


def project_assistant_context(payload: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(payload)
    if (result.get("data") or {}).get("intent") == "TRANSFORM":
        from app.core.mapping_context import project_mapping_context
        _scope_transform_semantics(result)
        original_workspace = deepcopy((result.get("context") or {}).get("workspace_context") or {})
        original_attributes = deepcopy((result.get("data") or {}).get("attributes"))
        result = project_mapping_context(result)
        # Preserve intentional NULL constants and the exact selected-row contract
        # even though the shared discovery projector removes empty values.
        if original_attributes is not None:
            result["data"]["attributes"] = original_attributes
        requested = {str(item.get("target_attribute") or "").rsplit(".", 1)[-1].upper()
                     for item in (result.get("data") or {}).get("attributes") or []}
        workspace = result["context"].setdefault("workspace_context", {})
        for key in ("page", "surface", "driving_relation_id", "filters", "project_id", "sttm_id", "checked_mapping_row_ids",
                    "derived_sources", "raw_mapping_sql", "parsed_mapping_model", "mapping_sql",
                    "mapping_preview_sql", "compiled_mapping_sql", "compiled_mapping_script_sql",
                    "compiled_mapping_preview_sql"):
            if key in original_workspace:
                workspace[key] = original_workspace[key]
        workspace["mapping_rows"] = [row for row in original_workspace.get("mapping_rows") or []
                                     if str(row.get("target_column") or "").rsplit(".", 1)[-1].upper() in requested]
    context = result.get("context") or {}
    workspace = context.get("workspace_context") or {}
    outcome = workspace.get("auto_map_outcome")
    if isinstance(outcome, dict) and any(
        outcome.get(key) is not None and str(outcome[key]) != str(context.get(key))
        for key in ("project_id", "sttm_id")
    ):
        raise ValueError("Auto-Map outcome belongs to a different workspace")
    message = str((result.get("data") or {}).get("message") or "").lower()
    # This is a request about a recorded decision, not a new mapping assessment.
    explain_outcome = explains_recorded_outcome((result.get("data") or {}).get("intent"), message, outcome)
    context["response_presentation"] = {
        "format": "Use Markdown inside user-visible answer/message strings; preserve the required JSON response contract.",
        "identifiers": "Use inline backticks for exact database, schema, table and column names, aliases, types and short expressions. Never alter identifier spelling or SQL to format it.",
        "emphasis": "Use **bold** for meaningful labels and important warnings. Prefer concise paragraphs or bullets; do not force short answers into Summary/Key Points. Use fenced sql blocks for multiline SQL.",
        "followups": "For a formatting-only request, restate the previous visible answer with improved Markdown without inventing facts, generating mapping proposals or changing mappings. Prior answers are historical, not proof of current workspace state.",
    }
    from app.core.mapping_sql import MappingSqlService
    from app.schema.sttm_builder import RelationNode
    readable_relations = []
    for raw_node in (context.get('relation_graph') or {}).get('nodes') or []:
        try:
            readable_relations.append(RelationNode.model_validate(raw_node))
        except ValueError:
            continue
    display_names = MappingSqlService._display_aliases(readable_relations)
    if display_names:
        context['response_presentation']['relation_display_names'] = display_names
        context['response_presentation']['alias_policy'] = (
            'In explanatory prose, use these readable relation names or physical table names instead of internal digest aliases. '
            'When quoting an existing expression or producing an executable proposal, retain its exact bound aliases; '
            'the compiler renders readable SQL consistently. Display labels never authorize a binding change.'
        )
    context["context_policy"] = {
        "current_workspace_is_authoritative": True,
        "auto_map_outcome_is_historical_proposal_not_accepted_mapping": True,
        "conversation_is_history_not_current_source_selection": True,
        "candidate_review": (
            "Use the full recorded Auto-Map outcome to explain selected bindings, confidence, "
            "ranked alternatives, and validation blockers. Candidates are suggestions, not accepted "
            "or necessarily executable mappings. Compare them against the current workspace for "
            "follow-up review; do not claim a mapping changed until the user applies a proposal."
        ),
    }
    if isinstance(outcome, dict):
        prior_hash = outcome.get("workspace_dependency_hash")
        current_hash = workspace.get("context_dependency_hash")
        context["context_policy"]["outcome_matches_current_workspace"] = (
            prior_hash == current_hash if prior_hash and current_hash else "not_verified"
        )
    if explain_outcome:
        # Explaining the run must not retrieve/reinterpret unrelated historical
        # recipes or claim that the run's conclusions were independently verified.
        for key in ("learning_context", "execution_context", "semantic_context", "datahub_context", "derived_source_lineage",
                    "relation_graph", "relationships", "selected_columns_by_table"):
            context.pop(key, None)
        context["context_policy"]["answer_scope"] = (
            "Explain the recorded Auto-Map reasons and compare with current mappings. "
            "Attribute reasons to that run, do not claim source data was checked. "
            "For a new assessment or rule, use a separate request with source semantics."
        )
    else:
        execution = context.get("execution_context") or {}
        learning = context.get("learning_context") or {}
        for key in list(execution):
            if key in learning and execution[key] == learning[key]:
                execution[key] = {"same_as": f"context.learning_context.{key}"}

    # Keep all current rules, modes, evidence, filters, driver, and proposal
    # fields. Exact equal strings may be referenced once, never shortened.
    for key in ("assistant_memory", "semantic", "semantic_bundle"):
        workspace.pop(key, None)
    if workspace.get("mapping_artifacts"):
        workspace["pending_mapping_proposals"] = workspace.pop("mapping_artifacts")
    for key in ("relation_graph", "source_tables", "relationships", "selected_columns_by_table"):
        if key in workspace and workspace[key] == context.get(key):
            workspace[key] = {"same_as": f"context.{key}"}
    if explain_outcome:
        # Executable SQL and derived snapshots are not needed to quote a run's
        # recorded reasons; they remain intact in the saved workspace.
        for key in ("derived_sources", "raw_mapping_sql", "mapping_sql", "mapping_preview_sql",
                    "compiled_mapping_sql", "compiled_mapping_script_sql", "compiled_mapping_preview_sql",
                    "relation_graph", "relationships", "selected_columns_by_table"):
            workspace.pop(key, None)
        workspace.pop("conversation_history", None)
    _factor_repeated_context_values(result)
    return result