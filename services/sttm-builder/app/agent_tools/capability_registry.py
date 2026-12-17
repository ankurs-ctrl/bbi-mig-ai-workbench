from __future__ import annotations
from app.core.exceptions import DelegatedSessionRequired, DelegatedCredentialsRotated

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import Any, Annotated, Literal, NamedTuple
from uuid import uuid4

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, ValidationError, WithJsonSchema

from app.agent_runs.models import AssistantIntent, ToolContract, ToolResult, ToolRisk
from app.agent_runs.contracts import (
    AutoMapExecutionSpecV1,
    PlanDecisionV1,
    PlanExecutionStepV1,
    ProjectDecisionV1,
    SourcePreparationSpecV1,
)
from app.agent_runtime.execution import (
    BudgetExceededError,
    ExecutionBudget,
    ExecutionCancelledError,
    ExecutionLeaseLostError,
    TraceEmitter,
    null_trace,
)
from app.agent_runtime.run_knowledge import CATALOG_CANDIDATE, DECISION, TOOL_RESULT, RunKnowledge
from app.agent_tools.contract_reader import normalize_fqn
from app.agent_tools.catalog_discovery import identifier_parts, MAX_BROAD_BATCHES


def _inline_contract_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Expose nested field contracts without dangling local $ref paths in tool schemas."""
    schema = model.model_json_schema()
    definitions = schema.get("$defs", {})
    def inline(value: Any) -> Any:
        if isinstance(value, list):
            return [inline(item) for item in value]
        if isinstance(value, dict):
            if "$ref" in value:
                return inline(definitions[value["$ref"].rsplit("/", 1)[-1]])
            return {key: inline(item) for key, item in value.items() if key != "$defs"}
        return value
    return inline(schema)


def _normalize_mapping_evidence(items: list[Any]) -> list[Any]:
    """Canonicalize an explicit singular reference without inventing a source."""
    normalized = []
    for raw in items:
        if not isinstance(raw, dict):
            normalized.append(raw)
            continue
        item = dict(raw)
        if "transformation" not in item and isinstance(item.get("transformation_rule"), str):
            item["transformation"] = item["transformation_rule"]
        column = item.get("source_column")
        table = item.get("source_table")
        if "source_columns" not in item and isinstance(column, str) and column.strip():
            column = column.strip()
            if "." not in column and isinstance(table, str) and table.strip():
                column = f"{table.strip()}.{column}"
            item["source_columns"] = [column]
        normalized.append(item)
    return normalized


def _auto_map_tool_schema() -> dict[str, Any]:
    schema = _inline_contract_schema(AutoMapExecutionSpecV1)
    schema["properties"]["mapping_evidence"]["items"] = {
        "type": "object",
        "properties": {
            "target_column": {"type": "string", "description": "Exact target column from the verified contract."},
            "source_columns": {"type": "array", "items": {"type": "string"}, "description": "Verified source columns, preferably DATABASE.SCHEMA.TABLE.COLUMN."},
            "mapping_mode": {"type": "string", "description": "direct, transformation, constant or attribute."},
            "constant_value": {"description": "User-supplied or evidence-supported literal for a constant mapping."},
            "transformation": {"type": "string", "description": "Proposed executable Snowflake expression; never a prose rule label."},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "evidence_ids": {"type": "array", "items": {"type": "string"}},
            "reasoning": {"type": "string"},
        },
        "required": ["target_column", "source_columns", "mapping_mode"],
    }
    return schema


def _canonical_source_decision(value: str, source: dict[str, Any]) -> str:
    """A descriptive verified graph list is not a different driving-table choice."""
    driver = str(source.get("driving_source") or "")
    planned = {str(table).upper() for table in [driver, *(source.get("supporting_sources") or [])] if table}
    tables = {token.upper() for token in re.findall(r"[A-Za-z_][\w$]*\.[A-Za-z_][\w$]*\.[A-Za-z_][\w$]*", value)}
    if driver and tables and driver.upper() in tables and tables <= planned:
        return driver
    return value


def _source_preparation_tool_schema() -> dict[str, Any]:
    schema = _inline_contract_schema(SourcePreparationSpecV1)
    schema['properties']['driving_source']['description'] = 'The verified physical driving table FQN. For a driving CTE, retain its physical base here and set is_driving_source=true on its complete derived_sources definition.'
    schema["properties"]["derived_sources"]["items"] = {
        "type": "object", "properties": {
            "name": {"type": "string"}, "sql": {"type": "string"},
            "base_source_tables": {"type": "array", "items": {"type": "object", "properties": {
                "database": {"type": "string"}, "schema": {"type": "string"}, "table": {"type": "string"}},
                "required": ["database", "schema", "table"]}},
            "is_driving_source": {"type": "boolean", "description": "Use this CTE as the mapping's driving relation."},
            "purpose": {"type": "string"},
        }, "required": ["name", "sql", "base_source_tables"],
    }
    schema["properties"]["filters"]["description"] = "Workspace filter fields: filter_sql (executable WHERE predicate), group_by_sql, order_by_sql. Filters already inside a driving CTE need not be duplicated."
    bindings = schema["properties"]["value_bindings"]["items"]["properties"]
    bindings["placeholder"]["description"] = "Firm Value reference $Name."
    bindings["resolved_value"]["description"] = "The current value explicitly supplied by the user or a current project attribute. If supplied, set resolution_status=resolved and approval_state=approved; never resolve a historical candidate without approval."
    return schema


def _normalize_source_preparation(value: dict[str, Any], *, prompt: str = "", prepared_driver: str | None = None, prepared_source: dict[str, Any] | None = None) -> dict[str, Any]:
    source = dict(value)
    derived = []
    for raw in source.get("derived_sources") or []:
        item = dict(raw)
        if "name" not in item and "cte_name" in item:
            item["name"] = item["cte_name"]
        if "base_source_tables" not in item and isinstance(item.get("base_table"), str):
            parts = item["base_table"].split(".")
            if len(parts) == 3:
                item["base_source_tables"] = [dict(zip(("database", "schema", "table"), parts))]
        if "is_driving_source" not in item:
            for alias in ("is_driving", "used_as_driving_source", "use_as_driving_source"):
                if alias in item:
                    item["is_driving_source"] = item[alias]
                    break
        derived.append(item)
    prepared = dict(prepared_source or {})
    if normalize_fqn(prepared.get("driving_source")) == normalize_fqn(source.get("driving_source")):
        for item in derived:
            if "is_driving_source" in item:
                continue
            matches = [prior for prior in prepared.get("derived_sources") or []
                if prior.get("is_driving_source") is True
                and (item.get("id") and item.get("id") == prior.get("id")
                     or item.get("name") and item.get("name") == prior.get("name"))
                and str(item.get("sql") or "").strip() == str(prior.get("sql") or "").strip()
                and str(item.get("sql") or "").strip()
                and {normalize_fqn(table) for table in item.get("base_source_tables") or []}
                    == {normalize_fqn(table) for table in prior.get("base_source_tables") or []}]
            if len(matches) == 1 and not any(other.get("is_driving_source") is True for other in derived):
                item["is_driving_source"] = True
    source["derived_sources"] = derived
    # A declared CTE is a selectable output, not an unverified physical table.
    # Adapt this equivalent representation only for one complete definition and
    # an unambiguous physical base. The normal scope/SQL checks still run below.
    driver = normalize_fqn(source.get('driving_source'))
    matches = [item for item in derived if normalize_fqn(item.get('name')) == driver and driver]
    if len(matches) == 1 and str(matches[0].get('sql') or '').strip():
        bases = {normalize_fqn(item) for item in matches[0].get('base_source_tables') or []}
        bases = {base for base in bases if len(identifier_parts(base)) == 3}
        preferred = normalize_fqn(prepared_driver)
        physical = preferred if preferred in bases else next(iter(bases)) if len(bases) == 1 else None
        other_drivers = [item for item in derived if item is not matches[0] and item.get('is_driving_source')]
        if physical and not other_drivers:
            source['driving_source'] = physical
            matches[0]['is_driving_source'] = True
    bindings = []
    for raw in source.get("value_bindings") or []:
        binding = dict(raw)
        if "candidate_value" not in binding and "value" in binding:
            binding["candidate_value"] = binding["value"]
        if not binding.get("name") and re.fullmatch(r"\$?[A-Za-z_][A-Za-z0-9_]*", str(binding.get("placeholder") or "")):
            binding["name"] = str(binding["placeholder"]).lstrip("$")
        if binding.get("name") and not str(binding.get("placeholder") or "").startswith("$"):
            binding["placeholder"] = "$" + str(binding["name"]).lstrip("$")
        binding["source"] = {"user_specified": "user_prompt", "user_provided": "user_prompt"}.get(binding.get("source"), binding.get("source"))
        # A current literal/target pair explicitly present in the request is
        # an available user-supplied value, not a historical-value approval.
        literal = binding.get("value")
        if binding.get("source") == "user_prompt" and isinstance(literal, (str, int, float, bool)):
            text = str(literal)
            quoted = "'" + text.replace("'", "''") + "'"
            explicit = any(re.search(
                rf"(?i)(?:{re.escape(quoted)}\s+AS\s+\"?{re.escape(str(column))}\"?(?![\w$])|"
                rf"(?<![\w$]){re.escape(str(column))}\s*(?:=|:)\s*{re.escape(quoted)}(?![\w$]))", prompt)
                for column in binding.get("target_columns") or [])
            if explicit and not binding.get("resolved_value"):
                binding.update(resolved_value=text, resolution_status="resolved", approval_state="approved",
                               applicability="current_project")
        bindings.append(binding)
    source["value_bindings"] = bindings
    return source


def _plan_submission_json_schema() -> dict[str, Any]:
    return {"type":"object", "additionalProperties":True, "properties": {
            "prepared_plan_ref": {"type": "string", "description": "Exact current-run prepared_plan_ref returned by evidence preparation. Supply only changed plan fields; the host materializes the complete plan and validates it."},
            "changes": {"type": "object", "additionalProperties": True, "description": "With prepared_plan_ref, put only chosen changes here. Nested source_preparation/auto_map changes may be partial; full contract validation runs after materialization."},
            "execution_steps": {"type": "array", "items": PlanExecutionStepV1.model_json_schema()},
            "normalized_intent": {"type": "string"},
            "source_preparation": _source_preparation_tool_schema(),
            "auto_map": _auto_map_tool_schema(),
            "project_decision": _inline_contract_schema(ProjectDecisionV1),
            "decisions": {"type": "array", "items": _inline_contract_schema(PlanDecisionV1)},
            "evidence_ids_used": {"type": "array", "items": {"type": "string"}},
        }}


class PlanValidationArguments(BaseModel):
    # LangChain's tool-call subset model copies annotation metadata but drops
    # Field.json_schema_extra. Keep the actual provider contract in metadata.
    plan: Annotated[dict[str, Any], WithJsonSchema(_plan_submission_json_schema())] = Field(
        description="Submit either prepared_plan_ref with changes, or a complete evidence-backed plan. Each SQL step must set query_kind and either sql or dynamic_sql.",
    )


def only_join_paths_open(review: dict[str, Any] | None) -> bool:
    """A prepared plan with its sources chosen whose blocking findings include missing join paths.

    Such a plan waits on decisions the join checkpoint makes (verified joins,
    earlier confirmations, or a user answer), not on further model research.
    """
    evidence = dict(review or {})
    source = dict(dict(evidence.get("plan_candidate") or {}).get("source_preparation") or {})
    unresolved = [str(value) for value in evidence.get("unresolved") or []]
    return bool(source.get("driving_source") and source.get("supporting_sources")
                and any("join path" in value.casefold() for value in unresolved))

class _RecordedSet(set):
    """A set whose new members are also recorded in conversation knowledge."""

    def __init__(self, record: Callable[[list[str]], None] | None = None) -> None:
        super().__init__()
        self._record = record

    def add(self, value: Any) -> None:
        is_new = value not in self
        super().add(value)
        if is_new and self._record is not None:
            self._record([value])

    def update(self, *groups: Iterable[Any]) -> None:
        values = [value for group in groups for value in group]
        new = [value for value in dict.fromkeys(values) if value not in self]
        super().update(values)
        if new and self._record is not None:
            self._record(new)

    def restore(self, values: Iterable[Any]) -> None:
        """Add members that are already recorded, without re-recording them."""
        super().update(values)


class SourceScope(NamedTuple):
    """Current intent, with object kind independent of identifier arity."""

    kind: Literal['table', 'schema']
    parts: tuple[str, ...]

    def matches(self, table: tuple[str, ...]) -> bool:
        if len(table) != 3:
            return False
        if self.kind == 'table':
            return len(self.parts) == 3 and table == self.parts
        return (len(self.parts) == 2 and table[:2] == self.parts
                or len(self.parts) == 1 and table[1:2] == self.parts)


class CapabilityRegistry:
    """Production capability index and the bounded tools exposed to the supervisor.

    The registry is deliberately explicit: a model never receives an unrestricted
    SQL, HTTP, or service-dispatch tool. Every callable has a risk class and a
    host-side authorization boundary.
    """

    # Per-thread "this tool call reached _execute" flag (see _trace_early_refusals).
    _execute_depth = threading.local()

    CONTRACTS = (
        ToolContract(name="resolve_source_scope", description="Resolve a business source estate separately from target/project lookup. Read project source graphs and published schema metadata; return evidence-backed options, never default to the Workbench database.", risk=ToolRisk.READ, required_scopes=["catalog:read", "project:read"]),
        ToolContract(name="read_mapping_graph", description="Read a caller-visible saved mapping graph before preparation. Page complete sources/joins/CTEs/rows/SQL records; history is not current authorization.", risk=ToolRisk.READ, required_scopes=["project:read", "sttm:read"]),
        ToolContract(name="read_mapping_definition", description="Read SQL from a caller-visible project's saved mapping without migration preparation.", risk=ToolRisk.READ, required_scopes=["project:read", "sttm:read"]),
        ToolContract(name="read_workbench_metadata_guide", description="Read known Workbench stores and the correct service routes without catalog scans.", risk=ToolRisk.READ),
        ToolContract(name="create_project_setup", description="Create an explicitly requested project, optionally with configured target-only template mapping shells.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"]),
        ToolContract(name="inspect_workbench_context", description="Read the authenticated run and UI context.", risk=ToolRisk.READ),
        ToolContract(name="search_catalog", description="Search caller-visible Snowflake table metadata.", risk=ToolRisk.READ, required_scopes=["catalog:read"], durable_reuse=True),
        ToolContract(name="search_catalog_batch", description="Resolve source/target naming variants with bounded, caller-visible database/schema metadata queries.", risk=ToolRisk.READ, required_scopes=["catalog:read"], durable_reuse=True),
        ToolContract(name="inspect_table_contract", description="Read a schema-qualified table contract.", risk=ToolRisk.READ, required_scopes=["catalog:read"]),
        ToolContract(name="inspect_table_contracts_batch", description="Read a bounded set of table contracts in one tool invocation; may execute multiple metadata queries.", risk=ToolRisk.READ, required_scopes=["catalog:read"]),
        ToolContract(name="profile_table", description="Read source rows with COUNT(*) inside an approved schema; not metadata-only or needed for ordinary orientation.", risk=ToolRisk.READ, required_scopes=["data:profile"], data_sensitivity="business", timeout_seconds=90, cost_class="medium"),
        ToolContract(name="execute_read_only_sql", description="Execute one bounded SELECT/CTE query against tables authorized or discovered in this run.", risk=ToolRisk.READ, required_scopes=["data:profile"], data_sensitivity="business", timeout_seconds=120, cost_class="medium"),
        ToolContract(name="retrieve_fir_evidence", description="Retrieve exact governed FIR evidence for a target contract.", risk=ToolRisk.READ, required_scopes=["fir:read"], durable_reuse=True),
        ToolContract(name="verify_proposed_relationships", description="Verify proposed joins against selected current source contracts and bounded data samples.", risk=ToolRisk.READ, required_scopes=["data:profile"], timeout_seconds=120),
        ToolContract(name="prepare_migration_evidence", description="Prepare one compact target-contract, stored-semantic, FIR, and precedent evidence package.", risk=ToolRisk.READ, required_scopes=["catalog:read", "semantic:read", "fir:read", "project:read"], durable_reuse=True),
        ToolContract(name="prepare_multi_target_evidence", description="Prepare evidence for several targets, infer cross-mapping dependencies, and stage one combined plan.", risk=ToolRisk.READ, required_scopes=["catalog:read", "semantic:read", "fir:read", "project:read"], cost_class="high"),
        ToolContract(name="list_project_templates", description="Inspect configured target templates before choosing project scope.", risk=ToolRisk.READ, required_scopes=["project:read"], durable_reuse=True),
        ToolContract(name="list_projects", description="List caller-visible migration projects and their status.", risk=ToolRisk.READ, required_scopes=["project:read"]),
        ToolContract(name="search_precedents", description="Rank earlier migration projects by exact target, same-named source tables and project text, with match reasons.", risk=ToolRisk.READ, required_scopes=["project:read"], durable_reuse=True),
        ToolContract(name="get_project_context", description="Read a project, its mappings, and configured precedents.", risk=ToolRisk.READ, required_scopes=["project:read"]),
        ToolContract(name="firm_values_inventory", description="List the firm values the planned target tables use, which the run's project holds, which are missing, and which projects hold them.", risk=ToolRisk.READ, required_scopes=["project:read"]),
        ToolContract(name="import_firm_values", description="Copy firm values from another project into the run's project after the user confirmed it.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"]),
        ToolContract(name="remember_preference", description="Save a standing preference or rule the user stated, for this user or everyone in the project.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"]),
        ToolContract(name="inspect_precedent_mapping", description="Inspect the active SQL lineage, joins, and CTEs of an exact-target historical mapping.", risk=ToolRisk.READ, required_scopes=["project:read"], durable_reuse=True),
        ToolContract(name="validate_migration_plan", description="Validate and stage the Deep supervisor's evidence-backed source-preparation and Auto Map plan before guarded execution.", risk=ToolRisk.READ, required_scopes=["sttm:read"]),
        ToolContract(name="source_mapping", description="Invoke the existing AGT_SOURCE_MAPPING through the prepared Auto Map execution stage.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], executor="execute_migration_workflow"),
        ToolContract(name="transformation_rule", description="Invoke the existing AGT_TRANSFORMATION_RULE only for prepared complex mappings after source selection.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], executor="execute_migration_workflow"),
        ToolContract(name="discover_relationships", description="Read active and semantic relationship candidates for selected tables.", risk=ToolRisk.READ, required_scopes=["catalog:read"], executor="execute_migration_workflow"),
        ToolContract(name="read_stored_semantic_context", description="Read stored semantic views, bundles, and projections already attached to the active workspace; generation is prohibited.", risk=ToolRisk.READ, required_scopes=["semantic:read"]),
        ToolContract(name="workbench_rag", description="Search the existing governed Workbench RAG sources and return cited knowledge results.", risk=ToolRisk.READ, required_scopes=["sttm:read"], durable_reuse=True),
        ToolContract(name="find_saved_target_mappings", description="Find the strongest exact-target historical source designs before preparing evidence.", risk=ToolRisk.READ, required_scopes=["sttm:read"]),
        ToolContract(name="search_run_attachments", description="Retrieve cited passages from parsed files uploaded to this Deep Agent run.", risk=ToolRisk.READ, required_scopes=["sttm:read"]),
        ToolContract(name="sql_analyst", description="Ask Cortex Analyst using an already-stored semantic view; semantic generation is prohibited.", risk=ToolRisk.READ, required_scopes=["semantic:read"]),
        ToolContract(name="validate_derived_source", description="Validate a derived source or CTE without materializing it.", risk=ToolRisk.READ, required_scopes=["sttm:edit"], executor="execute_migration_workflow"),
        ToolContract(name="save_derived_source", description="Save a run-owned derived source draft.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], requires_expected_revision=True, executor="execute_migration_workflow"),
        ToolContract(name="save_join_definition", description="Save a run-owned join definition draft.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], requires_expected_revision=True, executor="execute_migration_workflow"),
        ToolContract(name="save_query_rules", description="Save run-owned filters, grouping, ordering, and source query rules.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], requires_expected_revision=True, executor="execute_migration_workflow"),
        ToolContract(name="compile_mapping_sql", description="Compile mapping SQL through deterministic Workbench validation.", risk=ToolRisk.READ, required_scopes=["sttm:read"], executor="execute_migration_workflow"),
        ToolContract(name="preview_mapping_sql", description="Execute a bounded caller-authorized mapping preview.", risk=ToolRisk.READ, required_scopes=["data:profile"], data_sensitivity="business", cost_class="medium", executor="execute_migration_workflow"),
        ToolContract(name="reconcile_mapping_output", description="Execute row, key, and contract reconciliation gates.", risk=ToolRisk.READ, required_scopes=["data:profile"], data_sensitivity="business", cost_class="high", executor="execute_migration_workflow"),
        ToolContract(name="generate_mapping_tests", description="Generate specialist test candidates and audit target coverage; generation does not execute tests.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], executor="execute_migration_workflow"),
        ToolContract(name="run_mapping_contract_tests", description="Execute current-revision nullability and key assertions with read-only SQL and durable receipts.", risk=ToolRisk.READ, required_scopes=["data:profile", "sttm:read"], data_sensitivity="business", cost_class="high", executor="execute_migration_workflow"),
        ToolContract(name="convert_mapping_to_dbt", description="Create a run-owned dbt conversion artifact.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], executor="execute_migration_workflow"),
        ToolContract(name="inspect_run", description="Read current durable run, plan, budgets, artifacts, and approvals.", risk=ToolRisk.READ, executor="inspect_workbench_context"),
        ToolContract(name="retry_failed_action", description="Retry a classified transient run-owned action using the same idempotency key.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], executor="execute_migration_workflow"),
        ToolContract(name="cancel_run", description="Request cooperative cancellation at the next safe boundary.", risk=ToolRisk.DRAFT_WRITE, executor="control_plane"),
        ToolContract(name="execute_migration_workflow", description="Create or update run-owned draft mappings and execute validation gates.", risk=ToolRisk.DRAFT_WRITE, required_scopes=["sttm:edit"], requires_expected_revision=True, timeout_seconds=1800, cost_class="high"),
        ToolContract(name="prepare_publish_approval", description="Prepare an immutable artifact digest for human approval.", risk=ToolRisk.APPROVAL_REQUIRED, required_scopes=["sttm:publish"], requires_expected_revision=True),
        ToolContract(name="publish_approved_artifact", description="Publish only the exact human-approved artifact revision.", risk=ToolRisk.PUBLISH, required_scopes=["sttm:publish"], requires_expected_revision=True),
    )

    BUSINESS_METADATA: dict[str, dict[str, Any]] = {
        "resolve_source_scope": {"business_label":"Resolve source estate", "purpose":"Identify the actual business database/schema from current selection, project history and published metadata.", "prerequisites":["authenticated caller", "project/firm or schema hint"], "when_to_use":"Before table search when the business source estate is unknown.", "when_not_to_use":"When the exact source scope is already verified.", "expected_output":"Exact scoped candidates, provenance, ambiguity and remaining coverage", "cost_class":"bounded_metadata"},
        "read_mapping_graph": {"business_label":"Read saved mapping structure", "purpose":"Retrieve saved sources, target, driving relation, joins, CTEs, filters and SQL without migration preparation.", "prerequisites":["accessible project and mapping IDs"], "when_to_use":"When historical structure is needed to plan or explain a mapping.", "when_not_to_use":"As authorization for current source-data reads.", "expected_output":"Complete bounded section records with saved-version provenance", "cost_class":"bounded_metadata"},
        "inspect_workbench_context": {"business_label": "Read current Workbench context", "purpose": "Read authenticated project, page, and authorization scope.", "owning_agent": "supervisor", "prerequisites": ["authenticated user context"], "when_to_use": "First step for migration work.", "when_not_to_use": "Not needed for ordinary conversational answers.", "expected_output": "Authorized scope and current workspace references"},
        "search_catalog": {"business_label": "Discover Snowflake objects", "purpose": "Find caller-visible source and target candidates.", "owning_agent": "catalog discovery", "prerequisites": ["authenticated Snowflake session"], "when_to_use": "When concrete table names are unknown.", "when_not_to_use": "After viable candidates have already been verified.", "expected_output": "Ranked schema-qualified table candidates"},
        "search_catalog_batch": {"business_label": "Resolve source and target candidates", "purpose": "Test bounded business-name variants inside their declared database/schema scopes.", "owning_agent": "catalog discovery", "prerequisites": ["authenticated Snowflake session", "unknown concrete table names"], "when_to_use": "Once when no source or target is selected and several naming variants are plausible.", "when_not_to_use": "After concrete candidates have been verified.", "expected_output": "Candidates by term with per-database SQL batching and explicit scan metrics"},
        "inspect_table_contract": {"business_label": "Verify table contract", "purpose": "Inspect columns, data types, nullability, and keys.", "owning_agent": "catalog discovery", "prerequisites": ["schema-qualified candidate"], "when_to_use": "After catalog discovery.", "when_not_to_use": "For filesystem paths or unknown object names.", "expected_output": "Verified table contract"},
        "inspect_table_contracts_batch": {"business_label": "Verify table contracts", "purpose": "Inspect several independent source contracts in one bounded read.", "owning_agent": "catalog discovery", "prerequisites": ["caller-visible schema-qualified candidates"], "when_to_use": "When several source candidates need comparison.", "when_not_to_use": "For tables outside the authenticated catalog or source scope.", "expected_output": "Current contracts, per-table results and metadata-query coverage"},
        "retrieve_fir_evidence": {"business_label": "Retrieve governed mapping evidence", "purpose": "Load FIR precedent evidence for target columns.", "owning_agent": "evidence retrieval", "prerequisites": ["verified target contract"], "when_to_use": "Before proposing source mappings.", "when_not_to_use": "For unrelated conversational questions.", "expected_output": "Cited governed evidence"},
        "prepare_migration_evidence": {"business_label": "Prepare migration evidence", "purpose": "Bundle the verified target contract, stored semantic context, FIR cards, and selected precedent projects in one read-only operation.", "owning_agent": "supervisor", "prerequisites": ["verified source and target candidates"], "when_to_use": "Immediately after catalog discovery for a new mapping plan.", "when_not_to_use": "When an unchanged prior-run evidence package is already available.", "expected_output": "Compact evidence package ready for planning and specialist handoff"},
        "prepare_multi_target_evidence": {"business_label": "Prepare evidence for several targets", "purpose": "Prepare each requested target's evidence, infer cross-mapping dependencies from old mappings and governed learnings, and stage one combined multi-mapping plan.", "owning_agent": "supervisor", "prerequisites": ["two or more fully qualified target tables"], "when_to_use": "Once, when a request names several target tables or a whole target schema.", "when_not_to_use": "For a single target; use prepare_migration_evidence.", "expected_output": "Per-target readiness, inferred dependencies, and a staged combined plan"},
        "inspect_precedent_mapping": {"business_label": "Inspect historical mapping design", "purpose": "Compare saved source metadata with active historical SQL lineage and CTEs.", "owning_agent": "evidence retrieval", "prerequisites": ["exact-target precedent found in this run"], "when_to_use": "When the driving source or joins remain unresolved after evidence preparation.", "when_not_to_use": "For unrelated or out-of-scope mappings.", "expected_output": "Bounded historical source, join, CTE, and target-column evidence"},
        "search_precedents": {"business_label": "Find earlier projects to learn from", "purpose": "Rank earlier migration projects that mapped the same targets or used the same kind of source tables (another client's copy of the same source system), with the reason for each match.", "owning_agent": "evidence retrieval", "prerequisites": ["target tables or source tables or a description of the earlier work"], "when_to_use": "When the user refers to earlier work by name or description, or when current evidence lacks joins, CTEs or transformations that a similar earlier project may have solved.", "when_not_to_use": "When the evidence package already lists structural_precedent_projects that answer the need.", "expected_output": "Ranked project ids with match reasons, to pass as precedent_project_ids"},
        "list_projects": {"business_label": "List migration projects", "purpose": "List every caller-visible project with status.", "owning_agent": "evidence retrieval", "prerequisites": ["authenticated user context"], "when_to_use": "When the user asks what projects exist or wants to pick one by name.", "when_not_to_use": "To find precedents for a migration; use search_precedents, which ranks by relevance.", "expected_output": "Project list"},
        "get_project_context": {"business_label": "Read a project", "purpose": "Read one project's mappings and configured precedent links.", "owning_agent": "evidence retrieval", "prerequisites": ["a project id from the user, search_precedents or list_projects"], "when_to_use": "Before reusing or extending a specific project's mappings.", "when_not_to_use": "For ranking many candidate projects.", "expected_output": "Project, mappings and precedent links"},
        "firm_values_inventory": {"business_label": "Check firm values", "purpose": "Say which firm values (record type ids, transaction firm, backup owner, legacy id prefixes, ...) the planned targets use, which this project already holds, which are missing, and which projects hold the missing ones.", "owning_agent": "supervisor", "prerequisites": ["the planned target tables"], "when_to_use": "Once while planning, before asking the user anything about firm values.", "when_not_to_use": "When the plan has no target tables yet.", "expected_output": "Required, held and missing firm values with import sources"},
        "import_firm_values": {"business_label": "Import firm values", "purpose": "Copy firm values from another project into this one.", "owning_agent": "supervisor", "prerequisites": ["firm_values_inventory", "the user confirmed the import (a planning answer or an explicit request)"], "when_to_use": "Only after the user said to import from that project.", "when_not_to_use": "On your own judgement; values differ per firm.", "side_effects": "Creates project firm values (existing ones are kept unless overwrite is confirmed)", "expected_output": "Created, kept and unchanged firm values"},
        "remember_preference": {"business_label": "Remember a preference", "purpose": "Keep a standing rule the user stated so later runs apply it (listed in user_preferences).", "owning_agent": "supervisor", "prerequisites": ["the user asked to remember it, or stated it as a rule that applies beyond this request"], "when_to_use": "Once per stated rule, with scope project when it is about this firm's data and user when it is about how this person works.", "when_not_to_use": "For a one-off answer, a single column choice, or anything already in user_preferences.", "side_effects": "Adds a candidate learning shown in What the agent learned", "expected_output": "The saved preference id"},
        "validate_migration_plan": {"business_label": "Validate migration plan", "purpose": "Schema-check the Deep supervisor's evidence-backed source, target, join, CTE, preprocessing, and Auto Map decisions.", "owning_agent": "supervisor", "prerequisites": ["verified catalog candidates", "inspected contracts", "retrieved evidence"], "when_to_use": "Immediately before delegating a draft mutation workflow.", "when_not_to_use": "Read-only questions or incomplete discovery.", "expected_output": "A host-validated supervisor plan ready for guarded execution"},
        "source_mapping": {"business_label": "Propose source mappings", "purpose": "Generate source-to-target candidates.", "owning_agent": "AGT_SOURCE_MAPPING", "prerequisites": ["verified contracts", "governed evidence"], "when_to_use": "Within the compiled migration workflow.", "when_not_to_use": "Directly from the supervisor.", "side_effects": "Creates run-owned draft artifacts", "expected_output": "Source mapping proposals"},
        "transformation_rule": {"business_label": "Derive transformation rules", "purpose": "Resolve complex, derived, or many-to-one mappings.", "owning_agent": "AGT_TRANSFORMATION_RULE", "prerequisites": ["source mapping proposal", "complex transformation need"], "when_to_use": "Only for complex mappings.", "when_not_to_use": "Simple one-to-one mappings.", "side_effects": "Creates run-owned draft artifacts", "expected_output": "Transformation rules with evidence"},
        "execute_migration_workflow": {"business_label": "Compile migration draft", "purpose": "Create, compile, preview, reconcile, and validate run-owned drafts.", "owning_agent": "migration-workflow", "prerequisites": ["supervisor plan", "verified scope"], "when_to_use": "Through compiled sub-agent delegation only.", "when_not_to_use": "Never expose directly to the supervisor.", "side_effects": "Creates or updates run-owned drafts", "expected_output": "Validated draft and immutable receipts"},
        "generate_mapping_tests": {"business_label": "Generate mapping tests", "purpose": "Create governed test artifacts.", "owning_agent": "test specialist", "prerequisites": ["mapping SQL compiled and validated"], "when_to_use": "After validation gates pass.", "when_not_to_use": "Before mapping SQL compiles.", "side_effects": "Creates run-owned test artifacts"},
        "convert_mapping_to_dbt": {"business_label": "Create dbt artifact", "purpose": "Convert a validated mapping to dbt.", "owning_agent": "dbt specialist", "prerequisites": ["mapping SQL compiled and validated"], "when_to_use": "After validation gates pass.", "when_not_to_use": "Before mapping SQL compiles.", "side_effects": "Creates a run-owned dbt artifact"},
    }

    def __init__(
        self,
        *,
        context_provider: Callable[[], dict[str, Any]],
        workflow_executor: Callable[[list[str], list[str], dict[str, Any] | None], dict[str, Any]],
        workbench: Any | None,
        budget: ExecutionBudget,
        trace: TraceEmitter | None = None,
        allow_direct_mutation: bool = False,
        knowledge: RunKnowledge | None = None,
    ) -> None:
        self._context_provider = context_provider
        self._workflow_executor = workflow_executor
        self._workbench = workbench
        self._budget = budget
        self._trace = trace or null_trace
        self._knowledge = knowledge
        self._catalog_lock = threading.RLock()
        self._catalog_searches: dict[str, ToolResult] = {}
        self._recovery_state: dict[str, Any] = {}
        self._catalog_candidates: _RecordedSet = _RecordedSet(
            self._record_catalog_candidates if knowledge is not None else None
        )
        self._catalog_search_limit = MAX_BROAD_BATCHES
        self._validated_supervisor_plan: dict[str, Any] | None = None
        self._prepared_plan_candidate: dict[str, Any] | None = None
        # Per-target evidence for multi-target plans, keyed by upper-case FQN.
        self._prepared_plan_candidates: dict[str, dict[str, Any]] = {}
        self._multi_target_active = False
        self._multi_target_outcome: dict[str, Any] = {}
        self._multi_target_plan_candidate: dict[str, Any] | None = None
        self._prepared_plan_review: dict[str, Any] | None = None
        self._pending_supervisor_plan: dict[str, Any] | None = None
        self._evidence_failure: dict[str, Any] | None = None
        self._plan_validation_failure: dict[str, Any] | None = None
        self._recovery_state: dict[str, Any] = {}
        self._inspected_contracts: set[str] = set()
        self._verified_proposed_relationships: list[dict[str, Any]] = []
        self._precedent_targets: set[str] = set()
        self._automatic_evidence_targets: set[str] = set()
        self._plan_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self._active_run_id: str | None = None
        self._read_cache_lock = threading.Lock()
        self._read_cache: dict[str, ToolResult] = {}
        self._allow_direct_mutation = allow_direct_mutation

    def _take_broad_discovery(self):
        with self._catalog_lock:
            count=getattr(self,'_broad_batches',0)
            if count>=MAX_BROAD_BATCHES:return False
            self._broad_batches=count+1
            self._budget.record_execution_marker('broad_discovery_batches')
            return True

    def _save_discovery_state(self):
        if self._knowledge is None or not self._active_run_id: return
        workbench = self._workbench
        state = {key: getattr(workbench, key, None) for key in (
            '_catalog_schema_inventory', '_catalog_schema_inventories', '_catalog_schema_failures', '_scope_registry_failure', '_scoped_catalog_cache', '_catalog_failed_strategies', '_catalog_discovery_queries')}
        self._knowledge.put(DECISION, 'discovery:'+self._active_run_id, {
            'authority':self._discovery_authority(), 'workbench':state,
            'searches':{key:value.model_dump(mode='json') for key,value in self._catalog_searches.items()},
            'proposed_graphs':getattr(self,'_proposed_graphs',{}),
            'source_resolution':getattr(self,'_source_resolution',None), 'broad_batches':getattr(self,'_broad_batches',0),
            'progress_signatures':sorted(getattr(self,'_progress_signatures',set())),
            'plan_validation_failure':self._plan_validation_failure,
            'recovery_state':getattr(self,'_recovery_state',{}),
        })

    def _restore_discovery_state(self):
        self._proposed_graphs={};self._progress_signatures=set();self._source_resolution=None;self._recovery_state={};self._plan_validation_failure=None;self._broad_batches=int(self._budget.structured_snapshot().get('category_broad_discovery_batches',0))
        if self._knowledge is None or not self._active_run_id: return
        state=self._knowledge.get(DECISION,'discovery:'+self._active_run_id)
        if not state or state.get('authority')!=self._discovery_authority():return
        for key,value in state.get('workbench',{}).items():
            if self._workbench is not None and value is not None:setattr(self._workbench,key,value)
        self._catalog_searches={key:ToolResult.model_validate(value) for key,value in state.get('searches',{}).items()}
        self._source_resolution=state.get('source_resolution');self._broad_batches=max(self._broad_batches,int(state.get('broad_batches',0)))
        self._progress_signatures=set(state.get('progress_signatures',[]))
        self._proposed_graphs=state.get('proposed_graphs',{})
        self._plan_validation_failure=state.get('plan_validation_failure')
        self._recovery_state=state.get('recovery_state',{})

    def _meaningful_progress(self, name, result, safe_input):
        if result.status!='succeeded':return False
        data=result.data or {}; payload=None
        if name=='resolve_source_scope':
            self._source_resolution=dict(data)
            if data.get('resolution')=='resolved':payload=data.get('recommended_scopes') or data.get('recommended_scope')
        elif name in {'search_catalog','search_catalog_batch'}:
            payload=sorted(str(v) for v in data.get('candidates',[])) or None
        elif name in {'inspect_table_contract','inspect_table_contracts_batch'}:
            payload=(data.get('contracts') or data.get('column_contracts') or data.get('columns')) and {key:value for key,value in data.items() if key not in {'summary','timings','metrics'}} or None
        elif name in {'read_mapping_graph','read_mapping_definition'}:
            if name=='read_mapping_graph' and data.get('sources') and data.get('target_table') and data.get('sources_complete',True):
                target=normalize_fqn(data['target_table'])
                sources=tuple(dict.fromkeys(normalize_fqn(value) for value in data['sources'] if len(identifier_parts(value))==3))
                if target and sources:
                    proposals=self.__dict__.setdefault('_proposed_graphs',{})
                    variants=proposals.setdefault(target,[])
                    if list(sources) not in variants:variants.append(list(sources))
            payload={key:data.get(key) for key in ('project_id','sttm_id','version','section','offset','records','sources','mapping_sql')}
        elif name in {'list_projects','search_precedents'}:
            # New relevant project identities are evidence; reordered repeats
            # or changed narration must not renew the progress allowance.
            projects = data.get('projects') or []
            payload = sorted({str(v.get('project_id')) for v in projects
                              if isinstance(v,dict) and v.get('project_id')}) or None
        elif name == "find_saved_target_mappings":
            payload = sorted(row["sttm_id"] for row in data.get("designs") or []) or None
        elif name=='get_project_context' and data.get('project'):
            payload=data.get('project')
        elif name in {'retrieve_fir_evidence','read_stored_semantic_context','workbench_rag'}:
            payload=data.get('cards') or data.get('hits') or data.get('tables') or (data.get('semantic_context') if data.get('status') not in {'unavailable','missing'} else None)
        elif name in {'prepare_migration_evidence','prepare_multi_target_evidence'}:
            candidate=data.get('plan_candidate') or {}
            if dict(candidate.get('source_preparation') or {}).get('driving_source'):payload=candidate
        elif name=='validate_migration_plan':payload=data
        elif name in {'create_project_setup','execute_migration_workflow','import_firm_values','remember_preference'}:payload=data
        if name == 'search_run_attachments':
            seen = getattr(self, '_progress_signatures', set())
            new_passages = set()
            for passage in data.get('passages') or []:
                if not passage.get('evidence_id') or not passage.get('text'):
                    continue
                key = [name, passage['evidence_id'], passage.get('content_hash')]
                new_passages.add(hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest())
            if not new_passages.difference(seen):
                return False
            self._progress_signatures = seen | new_passages
            self._budget.record_progress()
            return True
        if not payload:return False
        signature=hashlib.sha256(json.dumps([name,payload],sort_keys=True,default=str).encode()).hexdigest()
        signatures=getattr(self,'_progress_signatures',set())
        if signature in signatures:return False
        signatures.add(signature);self._progress_signatures=signatures
        self._budget.record_progress()
        return True

    def _resolve_source_table_scope(self, value: str, context: dict[str, Any]) -> SourceScope:
        from app.agent_tools.workbench_knowledge import explicit_mapping_selection, _current_mapping_request_text

        parts = tuple(identifier_parts(value))
        scope = SourceScope('table', parts)
        if len(parts) not in (1, 2):
            return scope
        prompt = _current_mapping_request_text(str(context.get('prompt') or ''))
        prior = set()
        if re.search(r'\bkeep\s+(?:the\s+)?requested\s+single\s+source\b', prompt, re.I):
            prior_values = list(context.get('prior_requested_source_tables') or [])
            for message in context.get('conversation_history') or []:
                if isinstance(message, dict) and message.get('role') == 'user':
                    original = explicit_mapping_selection({'prompt': message.get('content')})
                    prior_values.extend(original.get('source_tables') or [])
            prior = {tuple(identifier_parts(table)) for table in prior_values
                     if len(identifier_parts(table)) == 3
                     and tuple(identifier_parts(table))[-len(parts):] == parts}
        # Prior user intent can pin a matching suffix, but is neither catalog
        # verification nor permission. Conflicting prior bindings fail closed.
        candidates = {tuple(identifier_parts(table)) for table in self._catalog_candidates
                      if len(identifier_parts(table)) == 3
                      and tuple(identifier_parts(table))[-len(parts):] == parts
                      and self._within_authorized_table_scope(table, context)}
        if prior:
            candidates = candidates & prior if len(prior) == 1 else set()
        return SourceScope('table', next(iter(candidates))) if len(candidates) == 1 else scope

    def _current_source_scopes(self) -> set[SourceScope]:
        """Keep table identity separate from schema scope through every input path."""
        context = self._context_provider()
        from app.agent_tools.workbench_knowledge import explicit_mapping_selection, _current_mapping_request_text
        selection = explicit_mapping_selection(context)
        if selection.get('source_tables'):
            return {self._resolve_source_table_scope(value, context) for value in selection['source_tables']}
        # A readable historical schema is not a current binding. Parse source
        # clauses, not generic "from schema" mentions or a short lookbehind.
        identifier = r'(?:"(?:[^"]|"")+"|[A-Za-z_][\w$]*)'
        qualified = rf'{identifier}(?:\s*\.\s*{identifier})*'
        prompt = _current_mapping_request_text(str(context.get('prompt') or ''))
        named = []
        boundary = (r'"(?:[^"]|"")*"|(?P<split>[;!?\n]|(?<!\s)\.(?=\s|$)(?!\s*")|'
                    r'\b(?:but|then)\b|\band\s+(?=(?:use|read|inspect|learn|review|consult)\b))')
        start = 0
        clauses = []
        for match in re.finditer(boundary, prompt, re.I):
            if match.group('split'):
                clauses.append(prompt[start:match.start()])
                start = match.end()
        clauses.append(prompt[start:])
        pattern = (rf'\b(?P<source>sources?)\s+(?:(?P<schema>schemas?)\s+(?:(?:is|are|from|in)\s+)?|'
                   rf'(?P<table>tables?)\s+(?:(?:from|in|is|are)\s+)?|'
                   rf'(?P<location>from|in|is|are)\s+(?:in\s+)?)?(?P<name>{qualified})')
        for clause in clauses:
            narration = re.sub(rf'{identifier}(?:\s*\.\s*{identifier})+', '', clause)
            narration = re.sub(r'"(?:[^"]|"")*"', '', narration)
            if re.search(r'\b(?:historical|history|precedents?|saved|earlier|old|previous)\b', narration, re.I):
                continue
            for match in re.finditer(rf'"(?:[^"]|"")*"|{pattern}', clause, re.I):
                if not match['source']:
                    continue
                prefix = re.sub(r'"(?:[^"]|"")*"', '', clause[:match.start()])
                if re.search(r"\b(?:not|never|don't|don\u2019t)\b", prefix, re.I):
                    continue
                value = match['name']
                def add_name(value: str) -> None:
                    # Explicit kind applies to every list member. In the legacy
                    # location grammar, a full table remains a table within a list.
                    is_schema = bool(match['schema'] or not match['table']
                                     and (match['location'] or '').lower() in {'from', 'in'}
                                     and len(identifier_parts(value)) <= 2)
                    named.append((value, is_schema))

                generic = {'CANDIDATES', 'TABLES', 'SCHEMAS', 'SCOPE', 'ESTATE', 'SYSTEM',
                           'FROM', 'IN', 'THE', 'CURRENT', 'SELECTED', 'SCHEMA', 'ARE', 'IS'}
                if match['schema'] or match['table'] or value.upper() not in generic:
                    add_name(value)
                    # Accept a list only immediately following an explicit source clause.
                    rest = clause[match.end():]
                    while extra := re.match(rf'\s*(?:,\s*(?:and\s+)?|and\s+)({qualified})', rest, re.I):
                        value = extra[1]
                        if value.upper() in {'ONLY', 'SOURCE', 'SOURCES', 'PREPARE', 'TARGET', 'TARGETS'}:
                            break
                        add_name(value)
                        rest = rest[extra.end():]
        scopes = set()
        for value, is_schema in named:
            parts = tuple(identifier_parts(value))
            scopes.add(SourceScope('schema', parts) if is_schema
                       else self._resolve_source_table_scope(value, context))
        if scopes:
            return scopes
        for value in context.get('authorized_source_scope') or context.get('source_tables') or []:
            parts = tuple(identifier_parts(value))
            if len(parts) >= 2:
                scopes.add(SourceScope('schema', parts[:2]))
        resolution = getattr(self, '_source_resolution', None) or {}
        if not scopes and resolution.get('resolution') == 'resolved':
            for value in resolution.get('recommended_scopes') or [resolution.get('recommended_scope')]:
                if isinstance(value, dict) and value.get('database') and value.get('schema'):
                    scopes.add(SourceScope('schema', (str(value['database']), str(value['schema']))))
        return scopes

    def _within_current_source_scope(self, table: str) -> bool:
        parts = tuple(identifier_parts(table))
        from app.agent_tools.workbench_knowledge import explicit_mapping_selection
        context = self._context_provider()
        selection = (explicit_mapping_selection(context)
                     or dict((self._prepared_plan_candidate or {}).get('mapping_selection') or {}))
        selected = selection.get('source_tables') or []
        if selected and not any(self._resolve_source_table_scope(value, context).matches(parts) for value in selected):
            return False
        scopes = self._current_source_scopes()
        return (len(parts) == 3 and self._within_authorized_table_scope(table, context)
                and (not scopes or any(scope.matches(parts) for scope in scopes)))

    def _record_target_research(self, target: str, **updates: Any) -> None:
        if not self._multi_target_active:
            return
        for item in self._multi_target_outcome.get('targets') or []:
            if item['target_table'] == target:
                if updates.get('status') != 'ready':
                    for key in ('plan_candidate', 'evidence', 'review'):
                        if not updates.get(key) and item.get(key):
                            updates.pop(key, None)
                item.update(deepcopy(updates))
                self._persist_plan_state()
                break

    def prerequisite_recovery(self):
        if getattr(self, '_multi_target_outcome', None):
            return ('Reuse retained evidence per requested target. Repair only targets still needing research within '
                    'the current source scope, then prepare_multi_target_evidence with target-specific sources. '
                    'Historical evidence is not permission to replace current bindings. Validate only ready mapping specs.')
        resolution=getattr(self,'_source_resolution',None) or {}
        if resolution.get('resolution') in {'ambiguous','unresolved'}:
            return 'Use the source-estate options already returned. Ask only about the genuine ambiguity; if none were verified, report the missing database/schema. Do not repeat discovery or validate a placeholder plan.'
        if resolution.get('resolution')=='resolved' and not dict(dict(self._prepared_plan_candidate or {}).get('source_preparation') or {}).get('driving_source'):
            return ('Source scope is resolved. Reuse the returned saved graph/SQL, inspect its exact current source and target contracts, '
                    'then call prepare_migration_evidence with those verified sources and target. Submit the resulting complete plan '
                    'through validate_migration_plan. Do not repeat project lookup, scope discovery or SQL section reads already supplied.')
        review=self._prepared_plan_review or {};candidate=self._prepared_plan_candidate or review.get('plan_candidate') or {}
        if not dict(candidate.get('source_preparation') or {}).get('driving_source'):
            return 'Resolve the project with filtered list_projects, then call resolve_source_scope using the firm/project hints. Read a relevant saved graph if available. Do not validate a plan until current source scope and bindings are established.'
        if self._plan_validation_failure:
            failure = self._plan_validation_failure
            target = dict(candidate.get("source_preparation") or {}).get("target_table")
            return (
                "Repair only the reported steps using the existing evidence. "
                f"Current target reference: prepared_evidence:{target}. "
                f"Latest issue: {failure.get('summary') or failure.get('error_code')}. "
                f"Required repairs: {failure.get('validation_errors') or []}."
            )
        return 'Use retained evidence to submit the complete plan via validate_migration_plan. Do not repeat completed discovery, contracts or preparation.'

    def _plan_state_key(self, run_id: str) -> str:
        return f"plan_state:{run_id}"

    def _persist_plan_state(self) -> None:
        """Keep the validated plan and prepared candidates with the run.

        A budget re-queue starts a new process: without this, the validated
        plan is lost and the supervisor researches every target again.
        """
        if self._knowledge is None or not self._active_run_id:
            return
        self._knowledge.put(DECISION, self._plan_state_key(self._active_run_id), {
            "run_id": self._active_run_id,
            "validated_supervisor_plan": (self._validated_supervisor_plan
                if not getattr(self, '_multi_target_active', False)
                or (self._validated_supervisor_plan or {}).get('mapping_specs') else None),
            "prepared_plan_candidate": (getattr(self, '_multi_target_plan_candidate', None)
                if getattr(self, '_multi_target_active', False) else self._prepared_plan_candidate),
            "multi_target_active": getattr(self, '_multi_target_active', False),
            "multi_target_outcome": getattr(self, '_multi_target_outcome', {}),
            "prepared_plan_candidates": self._prepared_plan_candidates,
            "prepared_plan_review": ({'target_table': '', 'multi_target_outcome': self._multi_target_outcome,
                'unresolved': [str(item['target_table']) + ': ' + str(item.get('error_code') or item['status'])
                               for item in self._multi_target_outcome.get('targets') or [] if item.get('status') != 'ready']}
                if getattr(self, '_multi_target_outcome', None) and not self._multi_target_plan_candidate
                else self._prepared_plan_review),
            "pending_supervisor_plan": (self._pending_supervisor_plan
                if not getattr(self, '_multi_target_active', False)
                or (self._pending_supervisor_plan or {}).get('mapping_specs') else None),
            "verified_proposed_relationships": getattr(self, "_verified_proposed_relationships", []),
        }, provenance={"run_id": self._active_run_id})

    def _prepared_plan_reference(self, candidate: dict[str,Any] | None = None) -> str | None:
        candidate=self._prepared_plan_candidate if candidate is None else candidate
        if not self._active_run_id or not candidate:
            return None
        # Snowflake VARIANT returns JSON 1.0 as 1. Preserve numeric identity
        # across durable hydration without conflating numbers and strings.
        def canonical(value):
            if isinstance(value,float) and value.is_integer():
                return int(value)
            if isinstance(value,dict):
                return {key:canonical(item) for key,item in value.items()}
            if isinstance(value,list):
                return [canonical(item) for item in value]
            return value
        payload=json.loads(json.dumps({'run_id':self._active_run_id,'plan':candidate},default=str))
        return hashlib.sha256(json.dumps(canonical(payload),sort_keys=True,separators=(',',':')).encode()).hexdigest()

    def _refresh_verified_join_review(self, candidate: dict[str, Any]) -> None:
        """Resolve only stale join findings; never validate or execute a plan."""
        from app.agent_tools.source_readiness import disconnected_plan_sources
        review = getattr(self, '_prepared_plan_review', None)
        if not review:
            return
        source = dict(candidate.get('source_preparation') or {})
        missing = disconnected_plan_sources(source.get('driving_source'), list(source.get('supporting_sources') or []),
                                            list(source.get('relationships') or []), list(source.get('derived_sources') or []))
        updated = deepcopy(review)
        updated['plan_candidate'] = deepcopy(candidate)
        updated['unresolved'] = [item for item in updated.get('unresolved') or []
            if not str(item).startswith('Current relationship evidence has no join path')]
        if missing:
            updated['unresolved'].append('Current relationship evidence has no join path for: ' + ', '.join(sorted(missing)))
        self._prepared_plan_review = updated if updated['unresolved'] else None

    def _materialize_plan_submission(self, plan: dict[str, Any]) -> dict[str, Any]:
        submitted=deepcopy(plan)
        reference=submitted.pop('prepared_plan_ref',None)
        if reference is None:
            return submitted
        candidates=[self._prepared_plan_candidate, *getattr(self,'_prepared_plan_candidates',{}).values()]
        base=next((candidate for candidate in candidates if isinstance(candidate,dict)
                   and reference==self._prepared_plan_reference(candidate)),None)
        if base is None and isinstance(reference,str) and reference.startswith('prepared_evidence:'):
            # Normalize only an exact current-run target alias, never a foreign
            # handle. Authorization and the complete plan checks still run.
            target=tuple(identifier_parts(reference.split(':',1)[1]))
            primary=self._prepared_plan_candidate
            matching=[candidate for candidate in getattr(self,'_prepared_plan_candidates',{}).values()
                if isinstance(candidate,dict) and target
                and tuple(identifier_parts(dict(candidate.get('source_preparation') or {}).get('target_table')))==target]
            if self._active_run_id and isinstance(primary,dict) and target and tuple(identifier_parts(
                    dict(primary.get('source_preparation') or {}).get('target_table')))==target:
                base=primary
            elif self._active_run_id and len(matching)==1:
                base=matching[0]
        if base is None:
            raise ValueError('The prepared plan reference is stale or belongs to a different run')
        changes=submitted.pop('changes',{})
        if not isinstance(changes,dict) or set(changes)&set(submitted) or set(changes)&{'prepared_plan_ref','changes'}:
            raise ValueError('Prepared plan changes must be an object without conflicting or reserved fields')
        submitted.update(changes)
        complete=deepcopy(base)
        for key,value in submitted.items():
            if key in {'source_preparation','auto_map'} and isinstance(value,dict):
                patch=deepcopy(value)
                if key=='auto_map' and isinstance(patch.get('mapping_evidence'),list) and patch['mapping_evidence']:
                    rows=deepcopy(dict(complete.get(key) or {}).get('mapping_evidence') or [])
                    positions={str(row.get('target_column') or '').upper():index for index,row in enumerate(rows)}
                    allowed={str(name).upper() for name in dict(complete.get(key) or {}).get('target_columns') or []} or set(positions)
                    seen=set()
                    for item in patch['mapping_evidence']:
                        if not isinstance(item,dict):
                            raise ValueError('Every mapping change must identify a target')
                        name=str(item.get('target_column') or '').upper()
                        if not name:
                            raise ValueError("Each mapping change must name a current target column.")
                        if name in seen:
                            raise ValueError(f"Submit one mapping change for target column {name}.")
                        if allowed and name not in allowed:
                            raise ValueError(f"Target column {name} is outside the current contract. Remove that mapping change or use the exact target column name.")
                        seen.add(name)
                        existing=rows[positions[name]] if name in positions else {}
                        revised={**existing,**item,'evidence_source':'current_plan','mandatory':True}
                        if existing.get('evidence_source'):
                            revised['adapted_from_evidence_source']=existing['evidence_source']
                        if name in positions:rows[positions[name]]=revised
                        else:positions[name]=len(rows);rows.append(revised)
                    patch['mapping_evidence']=rows
                complete[key]={**dict(complete.get(key) or {}),**patch}
            else:
                complete[key]=value
        return complete

    def _restore_plan_state(self, run_id: str) -> None:
        """Restore this run's validated plan after a re-queue; never another run's."""
        if self._knowledge is None or not run_id:
            return
        stored = self._knowledge.get(DECISION, self._plan_state_key(run_id))
        if not stored or str(stored.get("run_id") or "") != run_id:
            return
        self._multi_target_outcome = deepcopy(stored.get('multi_target_outcome') or {})
        self._multi_target_active = bool(stored.get('multi_target_active') or self._multi_target_outcome)
        self._multi_target_plan_candidate = deepcopy(stored.get('prepared_plan_candidate')) if self._multi_target_active else None
        plan = stored.get("validated_supervisor_plan")
        if isinstance(plan, dict) and plan.get("_deep_supervisor_validated"):
            self._validated_supervisor_plan = dict(plan)
        if isinstance(stored.get("prepared_plan_candidate"), dict):
            self._prepared_plan_candidate = deepcopy(stored["prepared_plan_candidate"])
        elif self._multi_target_active:
            self._prepared_plan_candidate = None
        if self._multi_target_active and not plan:
            self._validated_supervisor_plan = None
        if isinstance(stored.get("prepared_plan_review"), dict):
            self._prepared_plan_review = dict(stored["prepared_plan_review"])
        if isinstance(stored.get("pending_supervisor_plan"), dict):
            self._pending_supervisor_plan = dict(stored["pending_supervisor_plan"])
        self._verified_proposed_relationships = [dict(item) for item in stored.get('verified_proposed_relationships') or [] if isinstance(item, dict)]
        if isinstance(stored.get("prepared_plan_candidates"), dict):
            self._prepared_plan_candidates = {str(key): dict(value) for key, value in stored["prepared_plan_candidates"].items()
                                              if isinstance(value, dict)}

    def _record_catalog_candidates(self, tables: list[str]) -> None:
        if self._knowledge is None:
            return
        entries: list[tuple[str, dict[str, Any], list[str]]] = []
        for table in tables:
            key = normalize_fqn(table)
            if key.count(".") == 2:
                # Membership does not depend on the column contract; existence
                # and authorization are rechecked whenever the table is used.
                entries.append((key, {"table": key}, []))
        self._knowledge.put_many(CATALOG_CANDIDATE, entries, provenance={"run_id": self._active_run_id})

    def _restore_knowledge(self, trusted_context: dict[str, Any]) -> None:
        """Reload catalog scope verified earlier in this conversation.

        Called with the catalog lock held. Stored candidates are re-authorized
        against the current context; their contracts are revalidated against
        the live catalog when first used in this claim.
        """
        if self._knowledge is None:
            return
        restored = [key for key, _ in self._knowledge.values(CATALOG_CANDIDATE)
                    if self._within_authorized_table_scope(key, trusted_context)]
        stored = [key for key in self._knowledge.stored_contract_keys()
                  if self._within_authorized_table_scope(key, trusted_context)]
        self._catalog_candidates.restore([*restored, *stored])

    def _research_target_sources(
        self,
        target: str,
        prepare_evidence: Callable[..., dict[str, Any]],
        precedent_project_ids: list[str],
        hint_scope: list[str],
        research_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Current sources for one target, translated from its strongest precedent.

        Research evidence (no sources) names the target's exact or
        output-equivalent precedent; an already prepared research summary is
        reused. Its source tables are located in the schema the user asked
        for, by name and column signature. Returns the driving source first,
        or None when there is no precedent or no copy of it in a requested
        schema; the caller then reports the target instead of guessing.
        """
        if self._workbench is None:
            return None
        context = self._context_provider()
        summary = dict(research_summary or {})
        if not summary:
            research = prepare_evidence(source_tables=[], target_table=target, precedent_project_ids=precedent_project_ids)
            summary = dict(dict(research.get("data") or {}).get("research_summary") or {})
        exact = dict(summary.get("strongest_precedent_graph") or {})
        equivalents = list(summary.get("output_equivalent_precedents") or [])
        sttm_id = str(exact.get("sttm_id") or (equivalents[0] if equivalents else {}).get("sttm_id") or "")
        if not sttm_id:
            return None
        try:
            inspection = ToolResult.from_untrusted(self._workbench.inspect_precedent_mapping(
                sttm_id, target, output_equivalent=not exact.get("sttm_id"),
                requested_text=str(context.get("prompt") or ""),
                selected_scope=[*(context.get("authorized_source_scope") or []), *hint_scope],
            ), operation="inspect_precedent_mapping")
        except (BudgetExceededError, ExecutionCancelledError, ExecutionLeaseLostError,
                DelegatedSessionRequired, DelegatedCredentialsRotated):
            raise
        except Exception:  # noqa: BLE001 - the target is reported as needing research
            return None
        data = dict(inspection.data or {})
        requested = next((item for item in data.get("current_schema_counterparts") or []
                          if item.get("named_in_request") and self._within_current_source_scope(
                              str(item.get('schema') or '') + '._scope')), None)
        if requested is None:
            return None
        pairs = [item for item in [*(requested.get("identical") or []), *(requested.get("different_columns") or [])]
                 if self._within_current_source_scope(str(item.get('current_table') or ''))]
        by_leaf = {str(item["historical_table"]).rsplit(".", 1)[-1]: str(item["current_table"]).upper() for item in pairs}
        historical_driver = str(data.get("sql_driving_source_candidate") or data.get("saved_driving_source") or "")
        driver = by_leaf.get(historical_driver.strip('"').upper().rsplit(".", 1)[-1])
        tables = [str(item["current_table"]).upper() for item in pairs]
        with self._catalog_lock:
            self._catalog_candidates.update(
                table for table in tables if table.count(".") == 2 and self._within_authorized_table_scope(table, context))
        ordered = list(dict.fromkeys([driver, *tables] if driver else tables))
        self._trace("trace.action.completed", "succeeded",
                    f"Selected {len(ordered)} current source(s) for {target.rsplit('.', 1)[-1]} from precedent STTM "
                    f"{sttm_id}: {requested.get('identical_count')} identical in {requested.get('schema')}"
                    + (f", driving source {driver.rsplit('.', 1)[-1]}." if driver else "."),
                    {"trace_id": f"target-sources:{target}", "kind": "decision", "label": "Select sources per target",
                     "details": {"target": target, "precedent_sttm_id": sttm_id, "schema": requested.get("schema"),
                                 "driver": driver, "sources": ordered[:30]}})
        return {"precedent_sttm_id": sttm_id, "schema": requested.get("schema"), "driver": driver,
                "identical_count": requested.get("identical_count"),
                "different_columns": [item["current_table"] for item in requested.get("different_columns") or []],
                "sources": [table for table in ordered if table]}

    def _settle_target_joins(self, target: str, prepared: dict[str, Any]) -> dict[str, Any]:
        """Resolve one target's open join paths while several targets are prepared together.

        The same decisions the single-target join checkpoint makes, in the same
        order: a data-verified path above the confidence and margin thresholds
        is applied (when auto-apply is on), then a join the user confirmed
        earlier for these (or identically shaped) tables. A table that neither
        connects is left out of this target under the ``exclude`` policy, so
        the other targets are not held back; its columns become reviewable
        gaps and the decision is listed with the target. Under ``ask`` the
        target stays in needs_research. Every step is traced.
        """
        from app.agent_tools.join_research import research_questions, table_name

        workbench = self._workbench
        if workbench is None or not self._prepared_plan_candidate:
            return {}
        context = self._context_provider()
        state = {"run_id": context.get("run_id")}
        policy = str(getattr(getattr(workbench, "_settings", None), "migration_agent_multi_target_unjoined_policy", "exclude"))
        source = dict(self._prepared_plan_candidate.get("source_preparation") or {})
        driver = table_name(source.get("driving_source"))
        contracts: dict[str, dict[str, Any]] = {}
        tables = [source.get("driving_source"), *(source.get("supporting_sources") or [])]
        tables.extend(edge.get(side) for edge in dict(dict(prepared.get("data") or {}).get("relationship_graph") or {}).get("edges") or []
                      if isinstance(edge, dict) for side in ("left_table", "right_table"))
        for table in dict.fromkeys(table_name(value) for value in tables if value):
            try:
                inspected = workbench.inspect_table_contract(table)
            except Exception:  # noqa: BLE001 - an unreadable table cannot carry a join
                continue
            if getattr(inspected, "status", "") == "succeeded":
                contracts[table] = dict(inspected.data or {})
        questions = research_questions(prepared, contracts)
        auto = bool(workbench.auto_apply_verified_joins()) if callable(getattr(workbench, "auto_apply_verified_joins", None)) else False
        joins: list[dict[str, Any]] = []
        applied: list[dict[str, str]] = []
        resolved_tables = {driver}
        remaining: list[dict[str, Any]] = []
        for question in questions:
            best = next((option for option in list(question.get("options") or [])[:3] if option.get("recommended")), None)
            if auto and best and best.get("joins"):
                joins.extend(best["joins"])
                resolved_tables.update(table_name(join.get(side)) for join in best["joins"] for side in ("left_table", "right_table"))
                applied.append({"table": str(question.get("target")), "decision": "verified", "confidence": best.get("confidence")})
                if callable(getattr(workbench, "record_auto_resolved_join", None)):
                    workbench.record_auto_resolved_join(state, question, best)
            else:
                remaining.append(question)
        # Earlier confirmations may chain (A→B→driver): repeat while tables resolve.
        remember = getattr(workbench, "remembered_join_paths", None)
        while remaining and callable(remember):
            found = remember(state, [str(question.get("target") or "") for question in remaining], sorted(resolved_tables))
            progressed = False
            still: list[dict[str, Any]] = []
            for question in remaining:
                key = table_name(question.get("target"))
                path = found.get(key)
                if path and path.get("joins"):
                    joins.extend(path["joins"])
                    resolved_tables.add(key)
                    applied.append({"table": key, "decision": "remembered"})
                    if callable(getattr(workbench, "record_remembered_join", None)):
                        workbench.record_remembered_join(state, key, path)
                    progressed = True
                else:
                    still.append(question)
            remaining = still
            if not progressed:
                break
        excluded = [str(question.get("target") or "") for question in remaining]
        resolution = {"applied": applied, "left_out": [value.rsplit(".", 1)[-1] for value in excluded], "policy": policy}
        if excluded and policy != "exclude":
            return {"status": "needs_input", "join_resolution": resolution}
        if not joins and not excluded:
            return {}
        validation = self.apply_reviewed_join_path(joins, excluded=excluded)
        if validation.get("status") != "succeeded" and joins:
            # A reused join that no longer fits leaves only the verified ones.
            verified = [join for question in questions for option in list(question.get("options") or [])[:1]
                        if auto and option.get("recommended") for join in option.get("joins") or []]
            dropped = [str(question.get("target") or "") for question in questions
                       if not (auto and any(option.get("recommended") for option in list(question.get("options") or [])[:1]))]
            validation = self.apply_reviewed_join_path(verified, excluded=dropped)
            resolution["left_out"] = [value.rsplit(".", 1)[-1] for value in dropped]
            resolution["applied"] = [item for item in applied if item["decision"] == "verified"]
        if excluded:
            self._trace("trace.action.completed", "needs_review",
                        f"Left {', '.join(resolution['left_out'])} out of {target.rsplit('.', 1)[-1]}: no verified or "
                        "earlier-confirmed join connects it; its columns are listed for review.",
                        {"trace_id": f"multi-target-joins:{target}", "kind": "decision", "label": "Settle joins per target",
                         "details": {"target": target, **resolution}})
        return {**validation, "join_resolution": resolution}

    def verify_retained_source_designs(self, target: str, review: dict) -> list[dict]:
        """Check historical candidates using the same scoped contract tool as the agent."""
        from app.agent_tools.source_orientation import internal_tables

        if self._workbench is None:
            return []
        context = self._context_provider()
        settings = getattr(self._workbench, '_settings', None)
        internal = internal_tables(settings) if settings else set()
        target = normalize_fqn(target)
        eligible = lambda table: (
            table != target and tuple(identifier_parts(table)) not in internal
            and self._within_current_source_scope(table)
        )
        designs = []
        for lead in list(review.get('precedents') or [])[:5]:
            driver = normalize_fqn(lead.get('driver'))
            if not eligible(driver) or lead.get('unresolved_sql_binding'):
                continue
            dependencies = {}
            for columns in (lead.get('column_lineage') or {}).values():
                for column in columns:
                    parts = identifier_parts(column)
                    if len(parts) == 4:
                        from app.agent_tools.catalog_discovery import quote_identifier
                        table = normalize_fqn('.'.join(map(quote_identifier, parts[:3])))
                        dependencies.setdefault(table, set()).add(parts[3])
            tables = list(dict.fromkeys([driver, *[normalize_fqn(t) for t in lead.get('source_tables') or []], *dependencies]))
            if not all(eligible(table) for table in tables):
                continue
            designs.append((lead, tables, dependencies))
        if not designs:
            return []
        limit = int(getattr(settings, 'migration_agent_contract_batch_limit', 8))
        tables = list(dict.fromkeys(table for _, group, _ in designs for table in group))
        checks = dict(self._recovery_state.get('source_design_checks', {}))
        wanted = [table for table in tables if table not in checks][:limit]
        if wanted:
            inspect = next(tool for tool in self.tools() if tool.name == 'inspect_table_contracts_batch')
            result = inspect.invoke({'table_fqns': wanted})
            contracts = {normalize_fqn(row.get('table')): row for row in (result.get('data') or {}).get('contracts', [])}
            failures = {normalize_fqn(row.get('table')): row for row in (result.get('data') or {}).get('failures', [])}
            for table in wanted:
                contract = contracts.get(table)
                failure = failures.get(table, {})
                checks[table] = {
                    'status': 'verified' if contract else 'inconclusive' if failure.get('category') == 'timeout' else 'unavailable',
                    'columns': list((contract or {}).get('columns') or []),
                }
            self._recovery_state = {**self._recovery_state, 'source_design_checks': checks}
            self._save_discovery_state()
        verified = []
        for lead, group, dependencies in designs:
            if not all(checks.get(table, {}).get('status') == 'verified'
                       and dependencies.get(table, set()).issubset(set(checks[table]['columns'])) for table in group):
                continue
            verified.append({
                'sttm_id': str(lead.get('sttm_id') or ''),
                'project_id': str(lead.get('project_id') or ''),
                'project_name': lead.get('project_name') or lead.get('sttm_name'),
                'tables': group,
                'published': str(lead.get('sttm_status') or '').upper() == 'PUBLISHED',
                'working_copy': bool(lead.get('working_copy')),
                'strength': (int(bool(lead.get('has_mapping_sql'))), int(bool(lead.get('linked_project'))),
                             len(lead.get('column_lineage') or {}), int(lead.get('relationship_count') or 0)),
            })
        ordered = sorted(verified, key=lambda item: item['strength'], reverse=True)
        unique = {}
        for item in ordered:
            unique.setdefault((item['tables'][0], tuple(sorted(item['tables'][1:]))), item)
        return list(unique.values())[:2]

    def prepare_verified_source_design(self, target: str, design: dict) -> dict | None:
        prepare = getattr(self, '_prepare_evidence', None)
        if not callable(prepare):
            return None
        # On resume, the server's authorized contract receipts are durable
        # while the catalog picker is rebuilt. Reintroduce only the offered
        # design's exact verified identities. Preparation checks them again.
        checks = self._recovery_state.get('source_design_checks', {})
        context = self._context_provider()
        tables = design['tables']
        if any(checks.get(table, {}).get('status') != 'verified'
               or not self._within_current_source_scope(table) for table in tables):
            return None
        if not self._within_authorized_table_scope(target, context):
            return None
        with self._catalog_lock:
            self._catalog_candidates.update([target, *tables])
        project_id = design.get('project_id')
        self._recovery_state = {**self._recovery_state, 'selected_source_design': {
            'target': target, 'driver': tables[0], 'sources': sorted(tables), 'project_id': project_id,
        }}
        self._save_discovery_state()
        return prepare(source_tables=tables, target_table=target,
                       precedent_project_ids=[project_id] if project_id else [])

    def prepare_evidence_from_precedent_design(self) -> dict[str, Any] | None:
        """Host fallback after a stalled source decision: use the precedent's design on current tables.

        Takes the target of the pending plan review, selects the current copies
        of its strongest precedent's sources in the requested schema, and
        prepares evidence with them (driving source first). Every step is a
        normal traced tool call; the plan still goes through host validation.
        """
        context = self._context_provider()
        resolution = getattr(self, '_source_resolution', None) or {}
        if self._evidence_failure or (not (context.get('authorized_source_scope') or context.get('source_tables'))
                                      and resolution.get('resolution') != 'resolved'):
            return None
        review = dict(self._prepared_plan_review or {})
        target = str(review.get("target_table") or "").strip('"').upper()
        prepare = getattr(self, "_prepare_evidence", None)
        if not target or not callable(prepare):
            return None
        research = self._research_target_sources(
            target, prepare, [], [], research_summary=dict(review.get("research_summary") or {}))
        if not research or not research.get("sources"):
            return None
        return prepare(source_tables=list(research["sources"]), target_table=target, precedent_project_ids=[])

    def _precedent_search_defaults(self, query: str, source_tables: list[str] | None,
                                    target_tables: list[str] | None) -> tuple[str, list[str], list[str]]:
        context = self._context_provider()
        query = query.strip() or str(context.get('prompt') or '')
        # Omission may inherit explicit workspace selections; [] means none.
        sources = list(source_tables) if source_tables is not None else list(context.get('authorized_source_scope') or context.get('source_tables') or [])
        targets = list(target_tables) if target_tables is not None else list(context.get('authorized_target_scope') or context.get('target_tables') or [])
        internal=set()
        settings=getattr(getattr(self,'_workbench',None),'_settings',None)
        if settings is not None and source_tables is None:
            from app.agent_tools.source_orientation import internal_tables
            internal=internal_tables(settings)
        return query, [normalize_fqn(v) for v in sources if self._within_authorized_table_scope(normalize_fqn(v),context) and tuple(identifier_parts(v)) not in internal], [normalize_fqn(v) for v in targets if self._within_authorized_table_scope(normalize_fqn(v),context)]

    def _catalog_context(self):
        context=dict(self._context_provider())
        resolution=getattr(self,'_source_resolution',None) or {}
        if resolution.get('resolution')=='resolved':
            context['resolved_source_scopes']=resolution.get('recommended_scopes') or [resolution['recommended_scope']]
        return context

    def _discovery_authority(self):
        context = self._context_provider()
        return {key: context.get(key) for key in ('app_user_id','effective_role','authorized_schemas','authorized_source_scope','authorized_target_scope','evidence_revision')}

    def _durable_key(self, name: str, safe_input: dict[str, Any] | None) -> str:
        context = self._context_provider()
        signature = {
            "tool": name,
            "input": safe_input or {},
            # The same input can legitimately produce different results under
            # another effort policy or authorization scope.
            "effort": context.get("effort"),
            "authority": self._discovery_authority(),
            "project_id": context.get("project_id"),
        }
        encoded = json.dumps(signature, sort_keys=True, default=str, separators=(",", ":"))
        return f"{name}:{hashlib.sha256(encoded.encode('utf-8')).hexdigest()}"

    @staticmethod
    def _result_tables(result: ToolResult, safe_input: dict[str, Any] | None) -> list[str]:
        """Tables whose current contracts a read result was derived from."""
        tables: list[str] = [
            ref.split(":", 1)[1] for ref in result.evidence_refs if ref.startswith("table_contract:")
        ]
        for payload in (safe_input or {}, result.data or {}):
            for key in ("table_fqn", "target_table"):
                if isinstance(payload.get(key), str):
                    tables.append(payload[key])
            for key in ("source_tables", "table_fqns"):
                if isinstance(payload.get(key), list):
                    tables.extend(str(value) for value in payload[key])
        return sorted({normalize_fqn(value) for value in tables if len(identifier_parts(value)) == 3})

    def begin_run(self, trusted_context: dict[str, Any]) -> None:
        """Reset run-local caches and restore only server-verified catalog scope."""
        next_run_id = str(trusted_context.get("run_id") or "")
        if self._active_run_id is not None and self._active_run_id != next_run_id:
            self._validated_supervisor_plan = None
            self._prepared_plan_candidate = None
            self._prepared_plan_candidates = {}
            self._multi_target_active = False
            self._multi_target_outcome = {}
            self._multi_target_plan_candidate = None
            self._prepared_plan_review = None
            self._pending_supervisor_plan = None
            self._evidence_failure = None
        self._active_run_id = next_run_id
        if hasattr(self._workbench, '__dict__'):
            signature=json.dumps([next_run_id,self._discovery_authority()],sort_keys=True,default=str)
            previous=getattr(self._workbench,'_discovery_scope_signature',signature)
            if previous!=signature:
                for key in ('_orientation_graph_reads','_catalog_schema_inventories','_catalog_schema_failures',
                            '_scope_registry_failure','_scoped_catalog_cache','_catalog_failed_strategies','_catalog_discovery_queries'):
                    self._workbench.__dict__.pop(key,None)
            self._workbench._discovery_scope_signature=signature
            self._workbench._take_broad_discovery = self._take_broad_discovery
        self._prepared_plan_review = None
        self._evidence_failure = None
        with self._catalog_lock:
            self._catalog_searches.clear()
            self._catalog_candidates.clear()
            self._inspected_contracts.clear()
            self._verified_proposed_relationships = []
            self._precedent_targets.clear()
            self._automatic_evidence_targets.clear()
            prior = dict(trusted_context.get("page_context") or {}).get(
                "trusted_prior_run_evidence"
            ) or []

            def collect(value: Any, key: str = "") -> None:
                if isinstance(value, dict):
                    for child_key, child in value.items():
                        collect(child, str(child_key).casefold())
                elif isinstance(value, list):
                    for child in value:
                        collect(child, key)
                elif key in {"table", "table_fqn", "source_table", "target_table", "candidates"}:
                    candidate = normalize_fqn(value)
                    if self._within_authorized_table_scope(candidate, trusted_context):
                        self._catalog_candidates.add(candidate)

            collect(prior)
            self._restore_knowledge(trusted_context)
        self._restore_plan_state(next_run_id)
        self._restore_discovery_state()
        with self._read_cache_lock:
            self._read_cache.clear()

    def prepare_configured_target(self) -> dict[str, Any] | None:
        """Resolve an exact requested mapping through caller-visible target templates.

        Ambiguous or unavailable template targets remain a supervisor decision.
        This is a read-only fast path; the evidence builder still checks the
        physical contract, current authority, and complete source readiness.
        """
        context = self._context_provider()
        requested = [
            str(value).strip().upper()
            for value in context.get("requested_mappings") or []
            if str(value).strip()
        ]
        if (
            str(context.get("intent") or "") != AssistantIntent.NEW_MIGRATION_TASK.value
            or not requested
            or len(set(requested)) != len(requested)
            or self._workbench is None
            or str(dict(context.get("page_context") or {}).get("continuation_kind") or "") in {"READ_ONLY_SQL", "READ_ONLY_QA"}
        ):
            return None
        available = {tool.name: tool for tool in self.tools()}
        templates = available["list_project_templates"].invoke({})
        if templates.get("status") != "succeeded":
            return None
        matches: dict[str, set[str]] = {name: set() for name in requested}
        for template in dict(templates.get("data") or {}).get("templates") or []:
            for target in template.get("available_targets") or []:
                fqn = str(target.get("physical_fqn") or "").strip('"').upper()
                names = {
                    str(target.get("table_name") or "").upper(),
                    str(target.get("logical_target_key") or "").upper(),
                    str(target.get("logical_target_key") or "").split(".")[-1].upper(),
                }
                if (
                    fqn.count(".") == 2
                    and self._within_authorized_table_scope(fqn, context)
                ):
                    for name in requested:
                        if name in names:
                            matches[name].add(fqn)
        if any(len(matches[name]) != 1 for name in requested):
            return None
        selected = [next(iter(matches[name])) for name in requested]
        if len(set(selected)) != len(selected):
            return None
        candidates: list[dict[str, Any]] = []
        result: dict[str, Any] | None = None
        for target in selected:
            with self._catalog_lock:
                self._precedent_targets.add(target)
            result = available["inspect_table_contract"].invoke({"table_fqn": target})
            if result.get("status") != "succeeded":
                if len(selected) > 1:
                    self._prepared_plan_candidate = None
                    self._validated_supervisor_plan = None
                return result
            if len(selected) > 1 and (context.get("authorized_source_scope") or context.get("source_tables")):
                prepared = available["prepare_migration_evidence"].invoke({
                    "source_tables": list(context.get("authorized_source_scope") or context.get("source_tables") or []), "target_table": target, "precedent_project_ids": [],
                })
                if prepared.get("status") != "succeeded" or not isinstance(
                    dict(prepared.get("data") or {}).get("plan_candidate"), dict
                ):
                    self._prepared_plan_candidate = None
                    self._validated_supervisor_plan = None
                    return prepared
                candidates.append(dict(prepared["data"]["plan_candidate"]))
        if len(selected) > 1 and candidates:
            combined = dict(candidates[0])
            combined["mapping_specs"] = [
                {
                    "mapping_key": re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_"),
                    "target_table": target,
                    "source_preparation": candidate["source_preparation"],
                }
                for name, target, candidate in zip(requested, selected, candidates, strict=True)
            ]
            combined["auto_map"] = {
                **dict(combined.get("auto_map") or {}),
                "requested_mappings": list(context.get("requested_mappings") or []),
            }
            combined["evidence_ids_used"] = list(dict.fromkeys(
                evidence for candidate in candidates
                for evidence in candidate.get("evidence_ids_used") or []
            ))
            self._prepared_plan_candidate = combined
            self._validated_supervisor_plan = None
            self.validate_prepared_plan()
        return result

    def _search_catalog(self, search_term: str, limit: int, database=None, schema=None) -> ToolResult:
        """Bound broad discovery once the run already has viable candidates.

        The supervisor still chooses its own search terms. This host-side ceiling
        prevents a model loop from repeatedly scanning account metadata after it
        has enough evidence to inspect and rank concrete tables.
        """
        from app.agent_tools.catalog_discovery import identifier_parts
        key = json.dumps([search_term.strip(),limit,database,schema,self._discovery_authority()],sort_keys=True)
        with self._catalog_lock:
            cached = self._catalog_searches.get(key)
            if cached is not None:
                return cached.model_copy(deep=True)
            if (
                len(self._catalog_searches) >= self._catalog_search_limit
                and len(identifier_parts(search_term)) != 3
            ):
                return ToolResult(
                    status="succeeded",
                    summary="Broad discovery allowance reached. Inspect returned candidates or use exact qualified names. Unchecked scopes remain unknown.",
                    data={
                        "searches_used": len(self._catalog_searches),
                        "candidate_count": len(self._catalog_candidates),
                        "discovery_complete": False,
                    },
                    metrics={"searches_used": len(self._catalog_searches)},
                )

        raw_result = (
            self._workbench.search_catalog(search_term, limit, database=database, schema=schema, context=self._catalog_context())
            if self._workbench
            else ToolResult(
                status="failed",
                summary="Catalog discovery is unavailable.",
                error_code="capability_unavailable",
            )
        )
        result = ToolResult.from_untrusted(raw_result, operation="search_catalog")
        with self._catalog_lock:
            self._catalog_searches[key] = result.model_copy(deep=True)
            context = self._context_provider()
            for candidate in result.data.get("candidates") or []:
                if (
                    isinstance(candidate, (str, dict))
                    and (candidate if isinstance(candidate, str) else candidate.get("table"))
                    and self._within_authorized_table_scope(str(candidate if isinstance(candidate, str) else candidate["table"]), context)
                ):
                    self._catalog_candidates.add(normalize_fqn(candidate if isinstance(candidate, str) else candidate["table"]))
        return result

    @staticmethod
    def _within_authorized_table_scope(candidate: str, context: dict[str, Any]) -> bool:
        """The same application-scope check is used by all catalog read paths."""
        from app.agent_tools.catalog_discovery import authorized_scope
        return len(identifier_parts(candidate))==3 and authorized_scope(candidate,context)

    @staticmethod
    def _result_preview(data: dict[str, Any], *, limit: int = 12_000) -> dict[str, Any] | str:
        """Keep authorized tool evidence inspectable without bloating the event stream."""
        try:
            encoded = json.dumps(data, default=str, separators=(",", ":"))
        except (TypeError, ValueError):
            return "Result preview is unavailable."
        if len(encoded) <= limit:
            return data
        return f"{encoded[:limit]}… [truncated; full result remains in the durable run state]"

    def _execute(
        self,
        name: str,
        operation: Callable[[], Any],
        *,
        safe_input: dict[str, Any] | None = None,
        cache_read: bool = False,
    ) -> dict[str, Any]:
        # Marks this thread's tool call as recorded (see _trace_early_refusals).
        self._execute_depth.value = 1
        contract = next((item for item in self.CONTRACTS if item.name == name), None)
        responsibility = {
            **(contract.model_dump(mode="json") if contract else {}),
            **self.BUSINESS_METADATA.get(name, {}),
        }
        label = str(responsibility.get("business_label") or name.replace("_", " ").capitalize())
        intent = str(self._context_provider().get("intent") or AssistantIntent.NEW_MIGRATION_TASK.value)
        allowed = {str(value) for value in responsibility.get("allowed_intents") or []}
        if allowed and intent not in allowed:
            return ToolResult(
                status="denied",
                summary=f"{label} is not compatible with the current {intent} intent.",
                error_code="intent_tool_mismatch",
            ).model_dump(mode="json")
        activity = {
            "owning_specialist": responsibility.get("owning_agent"),
            "why_selected": responsibility.get("purpose"),
            "risk": responsibility.get("risk"),
        }
        cache_key = ""
        durable_key = ""
        reuse_scope = "run"
        if cache_read:
            cache_key = f"{name}:{json.dumps(safe_input or {}, sort_keys=True, default=str, separators=(',', ':'))}"
            with self._read_cache_lock:
                cached = self._read_cache.get(cache_key)
            if self._knowledge is not None and contract is not None and contract.durable_reuse:
                durable_key = self._durable_key(name, safe_input)
                if cached is None:
                    # Confirm, in one batched read, every contract the stored
                    # result was derived from before trusting it.
                    self._knowledge.ensure_verified(self._knowledge.dependencies(TOOL_RESULT, durable_key))
                    stored = self._knowledge.get(TOOL_RESULT, durable_key)
                    if stored is not None:
                        try:
                            cached = ToolResult.model_validate(stored.get("result") or {})
                        except ValidationError:
                            cached = None
                        if cached is not None:
                            reuse_scope = "conversation"
                            with self._read_cache_lock:
                                self._read_cache[cache_key] = cached.model_copy(deep=True)
            if cached is not None:
                self._budget.record_cache_hit()
                self._trace(
                    "tool.reused",
                    "succeeded",
                    f"Reused the verified {name.replace('_', ' ')} result from this {reuse_scope}.",
                    {
                        "trace_id": f"tool:{name}:reused:{uuid4().hex}",
                        "kind": "tool",
                        "label": label,
                        **activity,
                        "budget_cost": 0,
                        "reuse_scope": reuse_scope,
                        "sanitized_input": safe_input or {},
                        "evidence_refs": cached.evidence_refs,
                        "artifact_refs": cached.artifact_refs,
                        "metrics": {**cached.metrics, "cache_hit": True},
                        "result_preview": self._result_preview(cached.data),
                    },
                )
                return cached.model_dump(mode="json")
        if name in {'search_catalog','search_catalog_batch'}:
            terms=(safe_input or {}).get('search_terms') or [(safe_input or {}).get('search_term','')]
            broad=any(len(identifier_parts(term))!=3 for term in terms)
            if broad and not self._take_broad_discovery():
                return ToolResult(status='needs_input',summary='Use verified matches or resolve the source estate; broad discovery allowance is exhausted.',error_code='discovery_budget_reached',data={'coverage':'incomplete'}).model_dump(mode='json')
        trace_id = f"tool:{name}:{uuid4().hex}"
        self._trace(
            "tool.started",
            "running",
            f"{name.replace('_', ' ').capitalize()} started.",
            {
                "trace_id": trace_id,
                "kind": "tool",
                "label": label,
                **activity,
                "budget_cost": 1,
                "sanitized_input": safe_input or {},
            },
        )
        event_type = "tool.completed"
        event_status = "succeeded"
        started_at = time.perf_counter()
        budget_boundary: BudgetExceededError | None = None
        try:
            value = operation()
            result = ToolResult.from_untrusted(value, operation=name)
        except ExecutionCancelledError:
            result = ToolResult(
                status="failed",
                summary=f"{name.replace('_', ' ').capitalize()} stopped because the run was cancelled.",
                error_code="execution_cancelled",
            )
            event_type = "tool.cancelled"
            event_status = "cancelled"
        except BudgetExceededError as exc:
            # Traced as a failed call, then raised: the run continues in its
            # next bounded phase from the checkpoint instead of carrying on
            # with this tool's work (a target's evidence, say) silently missing.
            budget_boundary = exc
            result = ToolResult(
                status="failed",
                summary=f"{name.replace('_', ' ').capitalize()} stopped at the run's execution budget.",
                error_code="budget_exhausted",
            )
        except (DelegatedSessionRequired, DelegatedCredentialsRotated):
            raise
        except PermissionError as exc:
            result = ToolResult(status="denied", summary=str(exc), error_code="authorization_denied")
        except Exception as exc:
            from app.agent_tools.catalog_discovery import sql_diagnostics
            diagnostics=sql_diagnostics(exc)
            summary = f"{name.replace('_', ' ').capitalize()} failed safely."
            if name == "execute_read_only_sql":
                # Only include the bounded identifier token, never the SQL or raw exception.
                identifier = re.search(r"""invalid identifier ['"]+([A-Za-z_][A-Za-z0-9_$]{0,126})""", str(exc), re.I)
                if identifier:
                    diagnostics["invalid_identifier"] = identifier.group(1)
                    summary = f"Snowflake could not resolve {identifier.group(1)} in the query scope."
                elif diagnostics.get("native_code"):
                    summary = f"Snowflake rejected the preview (error {diagnostics['native_code']})."
            result = ToolResult(
                status="failed",
                summary=summary,
                error_code=diagnostics.get('native_code') or str(getattr(exc, "error_code", type(exc).__name__)),
                data={'diagnostics':diagnostics,'operation':name} if diagnostics else {},
            )
        if name == "execute_read_only_sql":
            self.last_sql_preview_failure = result.summary if result.status in {"failed", "denied"} else None
        if event_type != "tool.cancelled" and result.status != "succeeded":
            event_type = "tool.failed"
            event_status = result.status
        if cache_read and cache_key and result.status == "succeeded":
            with self._read_cache_lock:
                self._read_cache[cache_key] = result.model_copy(deep=True)
            if durable_key and self._knowledge is not None:
                self._knowledge.put(
                    TOOL_RESULT, durable_key, {"result": result.model_dump(mode="json")},
                    depends_on_tables=self._result_tables(result, safe_input),
                    provenance={"tool": name, "input": safe_input or {}, "run_id": self._active_run_id},
                )
        made_progress=self._meaningful_progress(name,result,safe_input)
        self._save_discovery_state()
        self._trace(
            event_type,
            event_status,
            result.summary,
            {
                "trace_id": trace_id,
                "kind": "tool",
                "label": label,
                **activity,
                "budget_cost": 1,
                "meaningful_progress": made_progress,
                "occurred_at": __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
                "artifact_refs": result.artifact_refs,
                "evidence_refs": result.evidence_refs,
                "metrics": {
                    **result.metrics,
                    "duration_ms": round((time.perf_counter() - started_at) * 1000),
                },
                "error_code": result.error_code,
                "result_preview": self._result_preview(result.data),
            },
        )
        if budget_boundary is not None:
            raise budget_boundary
        return result.model_dump(mode="json")

    def tools(self) -> list[StructuredTool]:
        def prepare_verified_target_evidence() -> dict[str, Any] | None:
            """Use an unambiguous verified target to recover its full source graph."""
            context = self._context_provider()
            if (
                str(context.get("intent") or "") != AssistantIntent.NEW_MIGRATION_TASK.value
                or str(dict(context.get("page_context") or {}).get("continuation_kind") or "") in {"READ_ONLY_SQL", "READ_ONLY_QA"}
                or self._validated_supervisor_plan is not None
                or len(context.get("requested_mappings") or []) > 1
                # Several named targets are prepared together by
                # prepare_multi_target_evidence; one inspected contract must
                # not trigger single-target evidence for whichever came first.
                or self._multi_target_active
                or len(context.get("prompt_named_targets") or []) > 1
            ):
                return None
            with self._catalog_lock:
                known_targets = {
                    normalize_fqn(value)
                    for value in context.get("authorized_target_scope") or []
                } | self._precedent_targets | set(getattr(self,'_proposed_graphs',{}))
                ready = sorted(self._inspected_contracts & known_targets)
                if len(ready) != 1 or ready[0] in self._automatic_evidence_targets:
                    return None
                target = ready[0]
            sources = list(context.get('authorized_source_scope') or context.get('source_tables') or [])
            if not sources:
                proposals=getattr(self,'_proposed_graphs',{}).get(target,[])
                if len(proposals)!=1 or not set(proposals[0])<=self._inspected_contracts:
                    return None
                sources=list(proposals[0])
            if not sources:return None
            with self._catalog_lock:self._automatic_evidence_targets.add(target)
            return prepare_migration_evidence(sources, target)

        def inspect_workbench_context() -> dict[str, Any]:
            """Inspect the user request, page context, authorized scope, and run budgets."""
            return self._execute(
                "inspect_workbench_context",
                lambda: ToolResult(status="succeeded", summary="Read the authenticated Workbench context.", data=self._context_provider()),
            )

        def read_workbench_metadata_guide(topic: str = '') -> dict[str, Any]:
            """Known store roles and configured names; documentation, not live data or SQL access."""
            from app.agent_tools.workbench_knowledge import metadata_guide
            return self._execute('read_workbench_metadata_guide', lambda: ToolResult(status='succeeded',
                summary='Read the Workbench metadata guide without catalog discovery.',
                data=metadata_guide(self._workbench._settings, topic)), safe_input={'topic':topic}, cache_read=True)

        def create_project_setup(project_name: str, template_id: str | None = None,
                                 source_system_key: str | None = None, target_database: str | None = None,
                                 target_schema: str | None = None) -> dict[str, Any]:
            """Create only the named project and configured target shells. Inspect templates once if needed.
            Not for source Auto-map, CTEs, joins, plan-only requests or publishing.
            """
            def run() -> ToolResult:
                context = self._context_provider()
                if not self._workbench or (context.get('effective_run_mode') or context.get('run_mode')) == 'plan':
                    return ToolResult(status='denied', summary='Direct project setup is unavailable in this mode.', error_code='project_setup_not_authorized')
                result = self._workbench.create_project_setup(context, project_name, template_id,
                    source_system_key, target_database, target_schema)
                if result.status == 'succeeded':
                    self._project_setup_result = result.model_dump(mode='json')
                    self._project_setup_run_id = context.get('run_id')
                return result
            return self._execute('create_project_setup', run, safe_input={'project_name':project_name,'template_id':template_id})

        def search_catalog(search_term: str, limit: int = 10, database: str | None = None, schema: str | None = None) -> dict[str, Any]:
            """Search scoped caller-visible metadata. Supply the schema argument when only a schema is known; caller-visible databases are resolved. Never put a schema in database. No account-wide table scan."""
            bounded_limit = max(1, min(limit, 25))
            return self._execute(
                "search_catalog",
                lambda: self._search_catalog(search_term, bounded_limit, database, schema),
                safe_input={"search_term": search_term, "limit": bounded_limit, "database":database, "schema":schema},
                cache_read=True,
            )

        def search_catalog_batch(search_terms: list[str], limit_per_term: int = 8, database: str | None = None, schema: str | None = None) -> dict[str, Any]:
            """Resolve up to eight naming variants with bounded scoped metadata. A schema alone is supported; do not pass it as database. Shared queries are cached."""
            terms = list(dict.fromkeys(
                " ".join(str(term).strip().split())
                for term in search_terms
                if str(term).strip()
            ))[:8]
            bounded_limit = max(1, min(limit_per_term, 15))
            def discover() -> ToolResult:
                from app.agent_tools.catalog_discovery import identifier_parts
                key = json.dumps([terms, bounded_limit, database, schema, self._discovery_authority()], sort_keys=True)
                with self._catalog_lock:
                    if key in self._catalog_searches:
                        return self._catalog_searches[key].model_copy(deep=True)
                    if len(self._catalog_searches) >= self._catalog_search_limit and not all(len(identifier_parts(term)) == 3 for term in terms):
                        return ToolResult(status="succeeded", summary="Broad discovery allowance reached. Inspect the verified candidates or supply exact qualified names; unchecked scopes remain unknown.",
                                          data={"discovery_complete":False, "discovery_allowance_exhausted":True,
                                                "candidates":sorted(self._catalog_candidates)})
                result = ToolResult.from_untrusted(
                    self._workbench.search_catalog_batch(terms, bounded_limit, database=database, schema=schema, context=self._catalog_context()) if self._workbench else ToolResult(status="failed", summary="Catalog discovery is unavailable.", error_code="capability_unavailable"),
                    operation="search_catalog_batch",
                )
                with self._catalog_lock:
                    self._catalog_searches[key] = result.model_copy(deep=True)
                    context = self._context_provider()
                    self._catalog_candidates.update(
                        normalize_fqn(value)
                        for value in result.data.get("candidates") or []
                        if self._within_authorized_table_scope(str(value), context)
                    )
                return result
            return self._execute(
                "search_catalog_batch",
                discover,
                safe_input={"search_terms": terms, "limit_per_term": bounded_limit, "database":database, "schema":schema},
                cache_read=True,
            )

        def inspect_table_contract(table_fqn: str) -> dict[str, Any]:
            """Read columns, types, nullability, and keys for a schema-qualified table."""
            if not self._within_authorized_table_scope(table_fqn, self._context_provider()):
                return ToolResult(status='denied',summary='Table is outside the current run scope.',error_code='authorization_denied').model_dump(mode='json')
            result = self._execute(
                "inspect_table_contract",
                lambda: self._workbench.inspect_table_contract(table_fqn) if self._workbench else ToolResult(status="failed", summary="Table inspection is unavailable.", error_code="capability_unavailable"),
                safe_input={"table_fqn": table_fqn},
                cache_read=True,
            )
            context = self._context_provider()
            if result.get("status") == "succeeded" and self._within_authorized_table_scope(table_fqn, context):
                with self._catalog_lock:
                    verified = normalize_fqn(table_fqn)
                    self._inspected_contracts.add(verified)
                    self._catalog_candidates.add(verified)
                prepared = prepare_verified_target_evidence()
                if prepared is not None:
                    result["prepared_evidence"] = {
                        "status": prepared.get("status"),
                        "summary": prepared.get("summary"),
                        "plan_validation": dict(prepared.get("data") or {}).get("plan_validation"),
                    }
            return result

        def inspect_table_contracts_batch(table_fqns: list[str]) -> dict[str, Any]:
            """Compare independent caller-visible source contracts in one turn."""
            tables = list(dict.fromkeys(normalize_fqn(value) for value in table_fqns if str(value).strip()))
            limit = int(getattr(getattr(self._workbench, "_settings", None),
                                "migration_agent_contract_batch_limit", 8))
            if not tables or len(tables) > limit:
                return ToolResult(status="failed", summary=f"Select between 1 and {limit} tables for contract inspection.",
                                  error_code="contract_batch_limit").model_dump(mode="json")
            context = self._context_provider()
            # DESC is itself exact catalog verification, just like the single-table
            # tool. A prior search is unnecessary for a qualified caller-scoped name.
            unknown = [table for table in tables
                       if len(identifier_parts(table)) != 3 or not self._within_authorized_table_scope(table, context)]
            if unknown:
                return ToolResult(status="needs_input",
                                  summary=("Inspect exact fully qualified tables inside the current caller/run scope. "
                                           "Use search_catalog_batch for incomplete names."),
                                  data={"unknown_tables": unknown},
                                  error_code="unverified_evidence_selection").model_dump(mode="json")

            def inspect() -> ToolResult:
                if self._workbench is None:
                    return ToolResult(status="failed", summary="Table inspection is unavailable.",
                                      error_code="capability_unavailable")
                contracts = []
                failures = []
                for table in tables:
                    try:
                        item = ToolResult.from_untrusted(
                            self._workbench.inspect_table_contract(table), operation="inspect_table_contract"
                        )
                    except (BudgetExceededError, ExecutionCancelledError, ExecutionLeaseLostError,
                            DelegatedSessionRequired, DelegatedCredentialsRotated):
                        raise
                    except Exception as exc:
                        from app.agent_tools.catalog_discovery import sql_diagnostics
                        diagnostics=sql_diagnostics(exc)
                        failures.append({"table":table,"error":type(exc).__name__,"operation":"inspect_contract",
                                         "diagnostics":diagnostics,"category":"timeout" if str(diagnostics.get('native_code','')).lstrip('0')=='630' else 'contract_unavailable'})
                        continue
                    if item.status == "succeeded":
                        contracts.append({"table": table, **item.data})
                    else:
                        failures.append({"table": table, "error_code": item.error_code})
                return ToolResult(
                    status="succeeded" if contracts else "failed",
                    summary=f"Verified {len(contracts)} of {len(tables)} current table contract(s).",
                    data={"contracts": contracts, "failures": failures},
                    metrics={"requested_count": len(tables), "verified_count": len(contracts)},
                    evidence_refs=[f"table_contract:{item['table']}" for item in contracts],
                )

            result = self._execute(
                "inspect_table_contracts_batch", inspect,
                safe_input={"table_fqns": tables}, cache_read=True,
            )
            if result.get("status") == "succeeded":
                with self._catalog_lock:
                    for item in dict(result.get("data") or {}).get("contracts") or []:
                        table = normalize_fqn(item.get("table"))
                        self._inspected_contracts.add(table)
                        self._catalog_candidates.add(table)
                prepared = prepare_verified_target_evidence()
                if prepared is not None:
                    result["prepared_evidence"] = {
                        "status": prepared.get("status"),
                        "summary": prepared.get("summary"),
                        "plan_validation": dict(prepared.get("data") or {}).get("plan_validation"),
                    }
            return result

        def profile_table(table_fqn: str) -> dict[str, Any]:
            """Run a source-data COUNT(*) in an approved schema, only when row profiling is needed."""
            if not self._within_authorized_table_scope(table_fqn,self._context_provider()):
                return ToolResult(status='denied',summary='Table is outside the run scope.',error_code='authorization_denied').model_dump(mode='json')
            return self._execute(
                "profile_table",
                lambda: self._workbench.profile_table(self._context_provider(), table_fqn) if self._workbench else ToolResult(status="failed", summary="Table profiling is unavailable.", error_code="capability_unavailable"),
                safe_input={"table_fqn": table_fqn},
            )

        def execute_read_only_sql(sql: str, max_rows: int = 20) -> dict[str, Any]:
            """Run a generated SELECT/CTE as a bounded caller-authorized preview."""
            configured_limit = int(getattr(self._workbench, "_sql_preview_max_rows", 20))
            bounded_rows = max(1, min(max_rows, configured_limit, 1000))
            context = self._context_provider()
            allowed_tables = {
                normalize_fqn(value)
                for value in [
                    *(context.get("authorized_source_scope") or []),
                    *(context.get("authorized_target_scope") or []),
                    *self._catalog_candidates,
                ]
                if len(identifier_parts(value)) == 3
            }
            safe_query = sql.strip()
            return self._execute(
                "execute_read_only_sql",
                lambda: self._workbench.execute_read_only_sql(
                    context,
                    safe_query,
                    max_rows=bounded_rows,
                    allowed_tables=allowed_tables,
                ) if self._workbench else ToolResult(
                    status="failed",
                    summary="Read-only SQL execution is unavailable.",
                    error_code="capability_unavailable",
                ),
                safe_input={
                    "sql_preview": re.sub(r"'(?:''|[^'])*'", "'<redacted>'", safe_query)[:12_000],
                    "max_rows": bounded_rows,
                },
            )

        def verify_proposed_relationships(relationships: list[dict[str, Any]]) -> dict[str, Any]:
            """Check up to eight proposed single-equality joins on selected sources.

            This is a read-only verification, not confirmation of business meaning.
            Use returned verified relationships and the new prepared_plan_ref in
            the plan. Unsupported composite/cast joins need an explicit CTE design.
            """
            from app.agent_tools.source_readiness import disconnected_plan_sources

            candidate = deepcopy(self._prepared_plan_candidate or {})
            source = dict(candidate.get('source_preparation') or {})
            from app.agent_tools.cte_join_bindings import resolve_passthrough_joins
            relationships = resolve_passthrough_joins(source, relationships)
            context = self._context_provider()
            selected = {normalize_fqn(value) for value in [source.get('driving_source'),
                        *(source.get('supporting_sources') or [])] if value}
            if not candidate:
                # Research may verify a proposed path before choosing the final
                # source graph. Inspect every exact object first; this grants no
                # authority to stage a plan or read any other table.
                selected = {normalize_fqn(join.get(side) or '') for join in relationships
                            for side in ('left_table', 'right_table')}
                missing_contracts = sorted(selected - self._inspected_contracts)
                attempted = set(self._recovery_state.get('join_contracts_attempted') or [])
                pending_contracts = sorted(set(missing_contracts) - attempted)
                if pending_contracts and relationships and len(relationships) <= 8:
                    limit = max(1, int(getattr(getattr(self._workbench, "_settings", None),
                                               "migration_agent_contract_batch_limit", 8)))
                    for start in range(0, len(pending_contracts), limit):
                        inspect_table_contracts_batch(pending_contracts[start:start + limit])
                    self._recovery_state["join_contracts_attempted"] = sorted(attempted | set(pending_contracts))
                missing_contracts = sorted(selected - self._inspected_contracts)
                if missing_contracts:
                    summary = 'Join verification requires current contracts for: ' + ', '.join(missing_contracts)
                    self._recovery_state = {**self._recovery_state, 'join_contract_blocker': summary}
                    self._save_discovery_state()
                    return ToolResult(status='needs_input', summary=summary,
                                      data={'missing_contracts': missing_contracts},
                                      error_code='join_contract_inspection_required').model_dump(mode='json')
            # Match the existing read-only SQL capability's exact-object scope.
            # Catalog discovery alone cannot broaden a restricted caller scope;
            # preparation already checked these selected objects, and Snowflake
            # executes the bounded aggregate using the initiating caller role.
            verified_tables = {normalize_fqn(value) for value in [
                *self._catalog_candidates, *(context.get('authorized_source_scope') or [])]}
            if (not selected or not relationships or len(relationships) > 8 or not self._workbench
                    or not selected <= verified_tables
                    or any(not self._within_authorized_table_scope(table, context) for table in selected)):
                return ToolResult(status='denied', summary='Join verification requires verified selected sources within the current caller scope.',
                                  error_code='join_verification_scope_invalid').model_dump(mode='json')
            for join in relationships:
                tables = {normalize_fqn(join.get(side) or '') for side in ('left_table', 'right_table')}
                conditions = join.get('conditions') or []
                if (not tables <= selected or len(conditions) != 1 or join.get('literal_filters')
                        or str(conditions[0].get('operator') or '=') != '='
                        or str(join.get('join_type') or 'LEFT').upper() != 'LEFT'):
                    return ToolResult(status='needs_input', summary='This verifier supports selected physical-source LEFT equality joins. A CTE with filters, aggregation, joins or changed keys must retain the complete derived-source SQL; do not retry the same physical verifier for that output.',
                                      error_code='join_verification_contract_unsupported').model_dump(mode='json')
            result = self._execute('verify_proposed_relationships',
                lambda: self._workbench.verify_proposed_relationships(sorted(selected), relationships),
                safe_input={'source_tables': sorted(selected), 'proposed_count': len(relationships)})
            data = dict(result.get('data') or {})
            verified = list(data.get('verified_relationships') or
                            (data.get('relationships') if result.get('status') == 'succeeded' else []) or [])
            if verified:
                self._recovery_state.pop('join_contract_blocker', None)
                self._save_discovery_state()
                proofs = {self._join_identity(v):v.get('cte_passthrough_sources')
                          for v in relationships if v.get('cte_passthrough_sources')}
                for relationship in verified:
                    if proof := proofs.get(self._join_identity(relationship)):
                        relationship['cte_passthrough_sources'] = proof
                self._verified_proposed_relationships = self._merge_join_evidence(
                    self._verified_proposed_relationships, verified)
                if not candidate:
                    self._persist_plan_state()
                    result['data'] = {**dict(result.get('data') or {}),
                        'next_action': 'prepare_migration_evidence_with_the_chosen_sources'}
                    return result
                source['relationships'] = self._merge_join_evidence(source.get('relationships') or [], verified)
                missing = disconnected_plan_sources(source.get('driving_source'),
                    list(source.get('supporting_sources') or []), source['relationships'], list(source.get('derived_sources') or []))
                if not missing:
                    source['unresolved_items'] = [item for item in source.get('unresolved_items') or []
                        if not str(item).startswith('Current relationship evidence has no join path')]
                candidate['source_preparation'] = source
                self._prepared_plan_candidate = candidate
                candidate_key = str(source.get('target_table') or '').strip('"').upper()
                if candidate_key in self._prepared_plan_candidates:
                    self._prepared_plan_candidates[candidate_key] = deepcopy(candidate)
                self._validated_supervisor_plan = None
                self._refresh_verified_join_review(candidate)
                self._persist_plan_state()
                result['data'] = {**dict(result.get('data') or {}),
                                  'prepared_plan_ref': self._prepared_plan_reference(),
                                  'disconnected_sources': missing}
            return result

        def retrieve_fir_evidence(target_table: str, target_columns: list[str]) -> dict[str, Any]:
            """Retrieve exact governed FIR evidence for target columns before proposing mappings."""
            return self._execute(
                "retrieve_fir_evidence",
                lambda: self._workbench.retrieve_fir_evidence(self._context_provider(), target_table, target_columns) if self._workbench else ToolResult(status="failed", summary="FIR retrieval is unavailable.", error_code="capability_unavailable"),
                safe_input={"target_table": target_table, "target_columns": target_columns},
                cache_read=True,
            )

        def find_saved_target_mappings(target_table: str) -> dict[str, Any]:
            """Find exact-target saved designs. Read the strongest graph and verify current source contracts."""
            context = self._context_provider()
            target_table = normalize_fqn(target_table)
            if not self._within_authorized_table_scope(target_table, context):
                return ToolResult(status="denied", summary="Target is outside the authorized scope.").model_dump(mode="json")
            lookup = getattr(self._workbench, "find_saved_target_mappings", None)
            if not callable(lookup):
                return ToolResult(status="failed", summary="Saved target lookup is unavailable.").model_dump(mode="json")
            return self._execute("find_saved_target_mappings", lambda: lookup(context, target_table),
                                 safe_input={"target_table": target_table}, cache_read=True)

        def prepare_migration_evidence(
            source_tables: list[str],
            target_table: str,
            precedent_project_ids: list[str] | None = None,
            target_columns: list[str] | None = None,
            precedent_sttm_ids: list[str] | None = None,
            field_rule_only: bool | None = None,
        ) -> dict[str, Any]:
            """Prepare verified evidence; specify columns and reference IDs for a field-rule subset."""
            target_table = normalize_fqn(target_table)
            context = self._context_provider()
            from app.agent_tools.workbench_knowledge import exclusive_source_scope

            from app.agent_tools.workbench_knowledge import explicit_mapping_selection
            selection = explicit_mapping_selection(context)
            if selection and normalize_fqn(selection.get('target_table')) != target_table:
                return ToolResult(status='needs_input', summary='The selected target differs from the requested mapping.',
                                  error_code='requested_target_mismatch').model_dump(mode='json')
            for key, supplied in (('target_columns', target_columns), ('precedent_sttm_ids', precedent_sttm_ids),
                                  ('field_rule_only', field_rule_only)):
                if supplied is not None:
                    if key == 'target_columns':
                        supplied = list(dict.fromkeys(normalize_fqn(value) for value in supplied))
                    if key in selection and selection[key] != supplied:
                        return ToolResult(status='needs_input', summary=f'The supplied {key} differs from the explicit request.',
                                          error_code='requested_mapping_scope_mismatch').model_dump(mode='json')
                    selection[key] = supplied
            if selection:
                selection.setdefault('target_table', target_table)
                selection.setdefault('source_tables', source_tables)
                context = {**context, 'mapping_selection': selection}
                source_tables = source_tables or list(selection.get('source_tables') or [])
            exclusive_sources = exclusive_source_scope(context)
            if exclusive_sources and not source_tables:
                source_tables = list(selection.get('source_tables') or context.get('authorized_source_scope') or [])
            # Only the first source is meaningful by position (it defines the
            # row grain); a canonical order for the rest lets an identical
            # selection reuse the stored evidence instead of rebuilding it.
            listed = list(dict.fromkeys(normalize_fqn(value) for value in source_tables or []
                                        if str(value).strip()))
            source_tables = listed[:1] + sorted(listed[1:])
            outside = [table for table in source_tables if not self._within_current_source_scope(table)]
            if outside:
                return ToolResult(status='needs_input', summary='Selected sources are outside the current requested source scope; history remains reference evidence only.',
                                  data={'outside_current_scope': outside}, error_code='current_source_scope_mismatch').model_dump(mode='json')
            selected = [*source_tables, target_table]
            known_tables = {
                normalize_fqn(value)
                for value in [
                    *(context.get("authorized_source_scope") or []),
                    *(context.get("authorized_target_scope") or []),
                    *self._catalog_candidates,
                ]
                if len(identifier_parts(value)) == 3
                and self._within_authorized_table_scope(str(value), context)
            }
            unknown = sorted({
                value for value in selected
                if normalize_fqn(value) not in known_tables
            })
            if unknown:
                return ToolResult(
                    status="needs_input",
                    summary="Migration evidence can only be prepared for verified table candidates.",
                    data={"unknown_tables": unknown},
                    error_code="unverified_evidence_selection",
                ).model_dump(mode="json")
            if not source_tables and precedent_project_ids is None and callable(
                getattr(self._workbench, "find_saved_target_mappings", None)
            ):
                leads = find_saved_target_mappings(target_table)
                designs = (leads.get("data") or {}).get("designs") or []
                if designs:
                    precedent_project_ids = list(dict.fromkeys(
                        str(design["project_id"]) for design in designs if design.get("project_id")
                    ))[:2]
            selected_design = self._recovery_state.get('selected_source_design') or {}
            if (precedent_project_ids is None and source_tables
                    and selected_design.get('target') == target_table
                    and selected_design.get('driver') == source_tables[0]
                    and selected_design.get('sources') == sorted(source_tables)
                    and selected_design.get('project_id')):
                # Omitted precedent IDs inherit the exact verified design. The
                # existing read cache can then reuse the same prepared evidence.
                precedent_project_ids = [selected_design['project_id']]
            projects = list(dict.fromkeys([*([str(context['project_id'])] if context.get('project_id') else []),
                                           *(precedent_project_ids or [])]))[:3]
            result = self._execute(
                "prepare_migration_evidence",
                lambda: self._workbench.prepare_migration_evidence(
                    context,
                    source_tables=source_tables,
                    target_table=target_table,
                    precedent_project_ids=projects,
                ) if self._workbench else ToolResult(
                    status="failed",
                    summary="Migration evidence preparation is unavailable.",
                    error_code="capability_unavailable",
                ),
                safe_input={
                    "source_tables": source_tables,
                    "target_table": target_table,
                    "precedent_project_ids": projects,
                    "attachment_ids": context.get("attachment_ids") or [],
                    "mapping_selection": selection,
                },
                cache_read=not any(item.get('target_table') == target_table
                                   and item.get('error_code') == 'retained_contract_changed'
                                   for item in self._multi_target_outcome.get('targets') or []),
            )
            data = result.get("data") if isinstance(result, dict) else None
            self._prepared_plan_review = None
            if result.get("status") != "succeeded":
                previous = self._evidence_failure or {}
                self._evidence_failure = {
                    "attempts": int(previous.get("attempts") or 0) + 1,
                    "error_code": result.get("error_code"),
                    "summary": result.get("summary"),
                }
            else:
                self._evidence_failure = None
            if isinstance(data, dict):
                candidate = data.get("plan_candidate")
                if isinstance(candidate, dict):
                    chosen = dict(candidate.get('source_preparation') or {})
                    bindings = [chosen.get('driving_source'), *(chosen.get('supporting_sources') or [])]
                    if any(not self._within_current_source_scope(value) for value in bindings if value):
                        # Keep historical rows/SQL as evidence, but never stage them as current bindings.
                        candidate = deepcopy(candidate)
                        chosen = {**chosen, 'driving_source': None, 'supporting_sources': [],
                                  'relationships': [], 'derived_sources': [],
                                  'unresolved_items': ['Historical sources do not match the current requested source scope.']}
                        candidate['source_preparation'] = chosen
                        data['plan_candidate'] = candidate
                    tables = {normalize_fqn(value) for value in [chosen.get('driving_source'),
                              *(chosen.get('supporting_sources') or [])] if value}
                    applicable = [join for join in getattr(self, "_verified_proposed_relationships", [])
                        if {normalize_fqn(join.get(side) or '') for side in ('left_table', 'right_table')} <= tables]
                    if applicable:
                        from app.agent_tools.source_readiness import disconnected_plan_sources
                        chosen['relationships'] = list({json.dumps(join, sort_keys=True): join for join in
                            [*list(chosen.get('relationships') or []), *applicable]}.values())
                        if not disconnected_plan_sources(chosen.get('driving_source'), list(chosen.get('supporting_sources') or []), chosen['relationships'], list(chosen.get('derived_sources') or [])):
                            chosen['unresolved_items'] = [item for item in chosen.get('unresolved_items') or []
                                if not str(item).startswith('Current relationship evidence has no join path')]
                        candidate['source_preparation'] = chosen
                    self._prepared_plan_candidate = dict(candidate)
                    self._prepared_plan_candidates[str(target_table).strip('"').upper()] = dict(candidate)
                    self._validated_supervisor_plan = None
                # Tables recovered from an exact caller-visible precedent were
                # rechecked through exact/scoped catalog reads by the Workbench adapter.
                # Promote them into this run's verified catalog set so the
                # subsequent plan validator can accept the complete source graph.
                with self._catalog_lock:
                    for value in data.get("source_tables") or []:
                        table = normalize_fqn(value)
                        if table.count(".") == 2 and self._within_current_source_scope(table):
                            self._catalog_candidates.add(table)
                    for bridge in dict(data.get("current_relationships") or {}).get("expansion_candidates") or []:
                        if not isinstance(bridge, dict) or bridge.get("column_contract_status") not in {"verified", "reversed_candidate"}:
                            continue
                        for value in (bridge.get("from_table"), bridge.get("related_table")):
                            table = str(value or "").strip('"').upper()
                            if table.count(".") == 2 and self._within_authorized_table_scope(table, context):
                                self._catalog_candidates.add(table)
                    # Tables on data-verified join candidates (bridges included)
                    # were read from the caller's current catalog.
                    graph_tables = {
                        str(edge.get(side) or "").strip('"').upper()
                        for edge in dict(data.get("relationship_graph") or {}).get("edges") or []
                        if isinstance(edge, dict) and dict(edge.get("verification") or {}).get("status") == "verified"
                        for side in ("left_table", "right_table")
                    }
                    self._catalog_candidates.update(
                        table for table in sorted(graph_tables)
                        if table.count(".") == 2 and self._within_authorized_table_scope(table, context)
                    )
                if isinstance(candidate, dict) and self._plan_validator is not None:
                    validation = self._plan_validator(candidate)
                    self._prepared_plan_review = None
                    data["plan_validation"] = {
                        key: validation.get(key)
                        for key in ("status", "summary", "error_code")
                        if validation.get(key) not in (None, "")
                    }
                    if validation.get("status") == "succeeded":
                        data["next_action"] = (
                            "Delegate the staged plan to migration-workflow now; in Plan mode it will stop at "
                            "the immutable Approve/Edit/Reject checkpoint before any draft write."
                        )
                    else:
                        details = dict(validation.get("data") or {})
                        unresolved = list(details.get("unresolved") or [])
                        unresolved.extend(
                            f"Derived source has no executable SQL: {name}"
                            for name in details.get("missing_sql") or []
                        )
                        unresolved.extend(
                            f"{item.get('path')}: {item.get('message')}"
                            for item in details.get("validation_errors") or []
                            if isinstance(item, dict)
                        )
                        if not unresolved:
                            unresolved = [str(validation.get("summary") or "Prepared plan validation failed.")]
                        self._prepared_plan_review = {
                            "target_table": target_table,
                            "error_code": validation.get("error_code"),
                            "summary": validation.get("summary"),
                            "unresolved": unresolved,
                            "evidence_refs": list(result.get("evidence_refs") or []),
                            "plan_candidate": dict(candidate),
                            "target_columns": list(dict(data.get("source_readiness") or {}).get("target_columns") or {}),
                            "target_column_contracts": list(dict(data.get("target_contract") or {}).get("column_contracts") or []),
                            "source_readiness": dict(data.get("source_readiness") or {}),
                            "historical_source_candidates": list(data.get("historical_source_candidates") or []),
                            "source_candidate_evidence": list(data.get("source_candidate_evidence") or []),
                            "research_summary": dict(data.get("research_summary") or {}),
                            "catalog_candidates": sorted(self._catalog_candidates),
                            "fir_cards": list(dict(data.get("fir") or {}).get("cards") or []),
                            "semantic_context": dict(data.get("stored_semantic_context") or {}),
                            "current_relationships": dict(data.get("current_relationships") or {}),
                            "relationship_graph": dict(data.get("relationship_graph") or {}),
                            "historical_relationship_candidates": list(data.get("historical_relationship_candidates") or []),
                            "precedents": list(data.get("exact_target_precedents") or []),
                        }
                self._record_target_research(target_table, status='needs_research',
                    plan_candidate=candidate if isinstance(candidate, dict) else {},
                    evidence={key: value for key, value in data.items() if key != 'plan_candidate'},
                    review=self._prepared_plan_review or {},
                    unresolved=list((self._prepared_plan_review or {}).get('unresolved') or []))
                if isinstance(candidate, dict):
                    self._persist_plan_state()
                    source_ready = bool(dict(candidate.get('source_preparation') or {}).get('driving_source'))
                    result['data']={
                        'prepared_plan_ref':self._prepared_plan_reference(),
                        'plan_submission_hint':(
                            'Submit plan={prepared_plan_ref: this reference, changes: your chosen changes} to validate_migration_plan. Nested changes may be partial; the materialized full plan still undergoes all checks.'
                            if source_ready else
                            'Target and historical evidence are retained, but no driving source is selected. Inspect current source candidates from the retained graph, then prepare evidence with the chosen sources before submitting a plan.'),
                        **{key:value for key,value in data.items() if key not in {'prepared_plan_ref','plan_submission_hint'}},
                    }
                    if not source_ready:
                        result['data']['source_preparation_status'] = 'sources_not_selected'
                        result['data']['next_action'] = 'inspect_current_sources_before_plan_submission'
                        candidates = list(dict.fromkeys(normalize_fqn(value) for value in data.get('historical_source_candidates') or []
                            if len(identifier_parts(value)) == 3 and self._within_authorized_table_scope(value,context)))
                        if candidates:
                            result['data']['next_tool'] = {'name':'inspect_table_contracts_batch',
                                'arguments':{'table_fqns':candidates[:8]}}
            return result

        def prepare_multi_target_evidence(
            target_tables: list[str],
            source_tables: list[str] | None = None,
            precedent_project_ids: list[str] | None = None,
            sources_by_target: dict[str, list[str]] | None = None,
        ) -> dict[str, Any]:
            """Prepare evidence for several targets and stage one multi-mapping plan.

            Every target gets its own sources, never one shared list: the
            sources_by_target entry when given (driving source first), otherwise
            the current copies of its strongest precedent's sources in the
            requested source schema. Evidence is then prepared exactly like
            prepare_migration_evidence. Cross-mapping dependencies are inferred
            from declared keys, governed learnings and old mappings, and one
            combined plan is staged with a mapping_spec per ready target.
            Targets whose evidence is incomplete are reported instead of
            blocking the rest.
            """
            from app.migration_workflow.dependency_inference import infer_mapping_dependencies

            limit = int(getattr(getattr(self._workbench, "_settings", None), "migration_agent_multi_target_limit", 10))
            targets = list(dict.fromkeys(normalize_fqn(value) for value in target_tables or [] if str(value).strip()))
            explicit_sources = {
                str(key).strip().strip('"').upper(): [str(value) for value in values or [] if str(value).strip()]
                for key, values in dict(sources_by_target or {}).items()
            }
            minimum = 1 if self._multi_target_active else 2
            if len(targets) < minimum or len(targets) > limit:
                return ToolResult(
                    status="failed",
                    summary=f"Provide between {minimum} and {limit} target tables; use prepare_migration_evidence for a new single target.",
                    error_code="multi_target_limit",
                ).model_dump(mode="json")
            not_qualified = [value for value in targets if len(identifier_parts(value)) != 3]
            if not_qualified:
                return ToolResult(
                    status="needs_input",
                    summary="Every target must be fully qualified as DATABASE.SCHEMA.TABLE; resolve names with search_catalog_batch first.",
                    data={"unqualified_targets": not_qualified},
                    error_code="unqualified_targets",
                ).model_dump(mode="json")
            prior = {item['target_table']: item for item in self._multi_target_outcome.get('targets') or []}
            from app.agent_runs.prompt_scope import extract_prompt_targets
            requested = list(dict.fromkeys([
                *(self._multi_target_outcome.get('requested_targets') or
                  [normalize_fqn(value) for value in extract_prompt_targets(str(self._context_provider().get('prompt') or ''))]),
                *targets,
            ]))
            qualified = [target for target in requested if len(identifier_parts(target)) == 3]
            if len(qualified) > limit:
                return ToolResult(status='needs_input', summary=f'The combined plan exceeds {limit} targets; retain the existing plan and narrow the request.',
                                  error_code='multi_target_limit').model_dump(mode='json')
            self._multi_target_active = True
            contracts = {target: inspect_table_contract(target) for target in targets}
            verified = {target for target, result in contracts.items() if result.get('status') == 'succeeded'}
            verified.update(target for target in qualified if target in self._inspected_contracts)
            aliases = {}
            for target in requested:
                parts = tuple(identifier_parts(target))
                matches = [value for value in qualified if tuple(identifier_parts(value))[-len(parts):] == parts]
                if 0 < len(parts) < 3 and len(matches) == 1 and matches[0] in verified:
                    aliases[target] = matches[0]
            requested = list(dict.fromkeys(aliases.get(target, target) for target in requested))
            self._multi_target_outcome = {'requested_targets': requested, 'targets': [
                deepcopy(prior.get(target, {'target_table': target, 'status': 'pending', 'unresolved': ['Evidence preparation not completed.']}))
                for target in requested]}
            self._multi_target_plan_candidate = None
            self._validated_supervisor_plan = None
            self._persist_plan_state()
            per_target: list[dict[str, Any]] = []
            ready: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

            def current_contracts(tables):
                snapshots = {}
                for table in tables:
                    result = inspect_table_contract(table)
                    if result.get('status') != 'succeeded':
                        return None
                    data = dict(result.get('data') or {})
                    snapshots[table] = {key: deepcopy(data.get(key) or [])
                                        for key in ('columns', 'column_contracts', 'key_columns')}
                return snapshots

            # Ready designs are immutable inputs to this repair. Verify their
            # contracts in this claim, but never rediscover their source choices.
            retained = set()
            for target in requested:
                entry = prior.get(target) or {}
                candidate = entry.get('plan_candidate')
                if entry.get('status') != 'ready' or not isinstance(candidate, dict):
                    continue
                retained.add(target)
                source = dict(candidate.get('source_preparation') or {})
                sources = [value for value in [source.get('driving_source'), *(source.get('supporting_sources') or [])] if value]
                snapshots = entry.get('verified_contracts')
                valid = (bool(snapshots) and bool(sources)
                         and all(self._within_current_source_scope(value) for value in sources)
                         and current_contracts([target, *sources]) == snapshots)
                if valid:
                    ready.append((target, deepcopy(candidate), deepcopy(entry.get('evidence') or {})))
                    self._prepared_plan_candidates[str(target).strip('"').upper()] = deepcopy(candidate)
                    self._record_target_research(target, **{key: value for key, value in entry.items() if key != 'target_table'})
                else:
                    self._record_target_research(target, status='needs_research', error_code='retained_contract_changed',
                        unresolved=['Recheck the retained target/source contracts before repairing this design.'])
            # Pass 1: sources per requested unresolved target only.

            chosen: list[dict[str, Any]] = []
            for target in targets:
                if target in retained:
                    continue
                contract = contracts[target]
                if contract.get("status") != "succeeded":
                    entry = {"target_table": target, "status": "unavailable",
                             "summary": contract.get("summary"), "error_code": contract.get("error_code"),
                             "unresolved": [contract.get('summary') or 'Target contract unavailable.']}
                    per_target.append(entry)
                    self._record_target_research(target, **{key: value for key, value in entry.items() if key != 'target_table'})
                    continue
                selection = "explicit"
                research: dict[str, Any] | None = None
                target_sources = explicit_sources.get(target) or explicit_sources.get(target.rsplit(".", 1)[-1]) or []
                if not target_sources and prior.get(target, {}).get('selected_sources'):
                    target_sources = list(prior[target]['selected_sources'])
                    selection = prior[target].get('source_selection') or 'retained'
                if not target_sources:
                    research = self._research_target_sources(
                        target, prepare_migration_evidence, list(precedent_project_ids or []), list(source_tables or []))
                    target_sources = list((research or {}).get("sources") or [])
                    selection = "precedent_counterparts" if target_sources else "shared"
                chosen.append({"target": target, "contract": dict(contract.get("data") or {}), "selection": selection,
                               "research": research, "sources": target_sources})
            # Pass 2: a target with no precedent gets sources proposed from the
            # schemas the request named or the other targets resolved to.
            context = self._context_provider()
            schemas = {
                str(item["research"].get("schema") or "").upper() for item in chosen if item["research"]
            } | {
                normalize_fqn(value).rsplit(".", 1)[0]
                for item in chosen for value in item["sources"] if len(identifier_parts(value)) == 3
            } | {
                normalize_fqn(value).rsplit(".", 1)[0] if len(identifier_parts(value)) == 3 else normalize_fqn(value)
                for value in [*(source_tables or []), *(context.get("authorized_source_scope") or []),
                              *(context.get("authorized_schemas") or [])] if str(value).count(".") in (1, 2)
            }
            schemas.discard("")
            current_scopes = self._current_source_scopes()
            if current_scopes:
                schemas = {schema for schema in schemas if self._within_current_source_scope(schema + '._scope')}
                from app.agent_tools.catalog_discovery import quote_identifier
                schemas.update('.'.join(quote_identifier(part) for part in scope.parts)
                               for scope in current_scopes if scope.kind == 'schema' and len(scope.parts) == 2)
            designs = [{"target": item["target"], "driving_source": item["sources"][0]} for item in chosen if item["sources"]]
            scout = getattr(self._workbench, "scout_target_sources", None)
            for item in chosen:
                if item["sources"] or not callable(scout):
                    continue
                proposal = dict(scout(item["target"], item["contract"], schemas=sorted(schemas),
                                      requested_text=str(context.get("prompt") or ""), known_designs=designs) or {})
                item["scout"] = proposal
                proposed = list(dict.fromkeys(normalize_fqn(value) for value in proposal.get('sources') or []))
                if any(not self._within_current_source_scope(value) for value in proposed):
                    proposed = []
                    item['scout']['reason'] = 'current_source_scope_mismatch'
                if proposed and not proposal.get("reason"):
                    with self._catalog_lock:
                        self._catalog_candidates.update(proposed)
                    item["sources"] = proposed
                    item["selection"] = "scouted"
            # Pass 3: evidence per target; open join paths are settled per target.
            min_joined = float(getattr(getattr(self._workbench, "_settings", None),
                                       "migration_agent_multi_target_min_joined_fraction", 0.5))

            def prepare_target(target: str, target_sources: list[str]) -> dict[str, Any]:
                self._prepared_plan_candidate = None
                self._prepared_plan_review = None
                prepared = prepare_migration_evidence(
                    source_tables=target_sources,
                    target_table=target,
                    precedent_project_ids=list(precedent_project_ids or []),
                )
                data = dict(prepared.get("data") or {})
                candidate = data.get("plan_candidate")
                validation = dict(data.get("plan_validation") or {})
                settled: dict[str, Any] = {}
                if (prepared.get("status") == "succeeded" and validation.get("status") != "succeeded"
                        and only_join_paths_open(self._prepared_plan_review)):
                    settled = self._settle_target_joins(target, prepared)
                    if settled.get("status") == "succeeded" and self._prepared_plan_candidate:
                        candidate = dict(self._prepared_plan_candidate)
                        validation = {key: settled.get(key) for key in ("status", "summary", "error_code")
                                      if settled.get(key) not in (None, "")}
                        # The spec is checked against this target's evidence: the settled graph.
                        self._prepared_plan_candidates[target] = dict(candidate)
                supporting = len(dict(dict(candidate or {}).get("source_preparation") or {}).get("supporting_sources") or [])
                left_out = len(dict(settled.get("join_resolution") or {}).get("left_out") or [])
                return {"prepared": prepared, "data": data, "candidate": candidate, "validation": validation,
                        "settled": settled, "sources": target_sources, "unresolved": list(
                            dict(self._prepared_plan_review or {}).get("unresolved") or
                            ([prepared.get('summary') or 'Evidence preparation incomplete.'] if validation.get('status') != 'succeeded' else [])),
                        "joined_fraction": supporting / (supporting + left_out) if supporting + left_out else 1.0}

            for item in chosen:
                target, selection, research = item["target"], item["selection"], item["research"]
                outcome_for = prepare_target(target, list(item["sources"]) or list(source_tables or []))
                # A reused design whose tables mostly do not join here was built
                # for another client's shape; one fresh proposal is compared.
                if (outcome_for["joined_fraction"] < min_joined and selection != "scouted" and callable(scout)
                        and not (explicit_sources.get(target) or explicit_sources.get(target.rsplit('.', 1)[-1]))):
                    proposal = dict(scout(target, item["contract"], schemas=sorted(schemas),
                                          requested_text=str(context.get("prompt") or ""),
                                          known_designs=[value for value in designs if value["target"] != target]) or {})
                    item["scout"] = proposal
                    proposed = list(dict.fromkeys(normalize_fqn(value) for value in proposal.get('sources') or []))
                    if any(not self._within_current_source_scope(value) for value in proposed):
                        proposed = []
                        item['scout']['reason'] = 'current_source_scope_mismatch'
                    if proposed and not proposal.get("reason"):
                        with self._catalog_lock:
                            self._catalog_candidates.update(proposed)
                        retry = prepare_target(target, proposed)
                        if retry["validation"].get("status") == "succeeded" and (
                                retry["joined_fraction"] > outcome_for["joined_fraction"]
                                or outcome_for["validation"].get("status") != "succeeded"):
                            outcome_for, selection = retry, "scouted_after_unjoinable_design"
                        elif outcome_for["candidate"]:
                            # Keep the first design; its evidence is the one to check against.
                            self._prepared_plan_candidates[target] = dict(outcome_for["candidate"])
                prepared, data, candidate, validation, settled = (
                    outcome_for["prepared"], outcome_for["data"], outcome_for["candidate"],
                    outcome_for["validation"], outcome_for["settled"])
                summary = dict(data.get("research_summary") or {})
                entry: dict[str, Any] = {
                    "target_table": target,
                    "summary": prepared.get("summary"),
                    "unresolved": [],
                    "error_code": None,
                    "source_selection": selection,
                    "selected_sources": list(outcome_for['sources']) or list(dict.fromkeys(value for value in [
                        dict(candidate or {}).get('source_preparation', {}).get('driving_source'),
                        *(dict(candidate or {}).get('source_preparation', {}).get('supporting_sources') or []),
                    ] if value)),
                    **({"source_research": {key: research.get(key) for key in ("precedent_sttm_id", "schema", "driver",
                                                                              "identical_count", "different_columns")}}
                       if research else {}),
                    **({"source_scout": {key: item["scout"].get(key) for key in (
                        "reason", "confidence", "driving_source", "sources", "rationale", "rejected_names")}}
                       if item.get("scout") else {}),
                    **({"join_resolution": settled.get("join_resolution")} if settled.get("join_resolution") else {}),
                    "plan_validation": validation,
                    # Bounded: the full research stays in the per-target evidence.
                    "research_summary": {key: summary.get(key) for key in (
                        "target_column_count", "current_source_count", "next_action") if key in summary},
                }
                if prepared.get("status") == "succeeded" and isinstance(candidate, dict) and validation.get("status") == "succeeded":
                    entry["status"] = "ready"
                    source = dict(candidate.get('source_preparation') or {})
                    bound_sources = [value for value in [source.get('driving_source'), *(source.get('supporting_sources') or [])] if value]
                    entry['verified_contracts'] = current_contracts([target, *bound_sources])
                    if entry['verified_contracts']:
                        ready.append((target, dict(candidate), data))
                    else:
                        entry.update(status='needs_research', error_code='contract_unavailable',
                                     unresolved=['Selected target/source contracts could not be verified.'])
                else:
                    entry["status"] = "needs_research"
                    entry["unresolved"] = outcome_for["unresolved"]
                    entry["error_code"] = validation.get("error_code") or prepared.get("error_code")
                per_target.append(entry)
                self._record_target_research(target, **{key: value for key, value in entry.items() if key != 'target_table'},
                                             plan_candidate=candidate or {},
                                             evidence={key: value for key, value in data.items() if key != 'plan_candidate'})

            per_target = deepcopy(self._multi_target_outcome['targets'])
            ready.sort(key=lambda item: requested.index(item[0]))
            specs: list[dict[str, Any]] = []
            used_keys: set[str] = set()
            target_columns: dict[str, list[str]] = {}
            precedent_lineage: dict[str, list[dict[str, Any]]] = {}
            fir_cards: dict[str, list[dict[str, Any]]] = {}
            for target, candidate, data in ready:
                leaf = target.split(".")[-1]
                key = re.sub(r"[^a-z0-9]+", "_", leaf.casefold()).strip("_") or "mapping"
                if key in used_keys:
                    key = re.sub(r"[^a-z0-9]+", "_", target.casefold()).strip("_")
                used_keys.add(key)
                source_preparation = dict(candidate.get("source_preparation") or {})
                source_preparation["target_table"] = target
                specs.append({
                    "mapping_key": key,
                    "mapping_name": leaf,
                    "target_table": target,
                    "source_preparation": source_preparation,
                    "auto_map": dict(candidate.get("auto_map") or {}),
                })
                columns = dict(data.get("target_contract") or {}).get("columns") or []
                target_columns[target] = [
                    str(column.get("name") if isinstance(column, dict) else column) for column in columns
                ]
                precedent_lineage[target] = list(data.get("exact_target_precedents") or [])
                fir_cards[target] = list(dict(data.get("fir") or {}).get("cards") or [])
            edges, dependency_candidates = infer_mapping_dependencies(
                specs,
                target_columns=target_columns,
                precedent_lineage=precedent_lineage,
                fir_cards=fir_cards,
            )
            needs_research = [item for item in per_target if item["status"] != "ready"]
            inventory_reader = getattr(self._workbench, "firm_values_inventory", None)
            firm_inventory = inventory_reader(context, [target for target in requested if len(identifier_parts(target)) == 3]) if callable(inventory_reader) else ToolResult(
                status="succeeded", summary="Firm-value inventory is unavailable in this runtime.", data={})
            firm_inventory_data = dict(firm_inventory.data or {}) if firm_inventory.status == "succeeded" else {}
            import_sources = list(firm_inventory_data.get("import_sources") or [])
            missing_firm_values = [str(item.get("name") or "") for item in firm_inventory_data.get("missing") or []
                                   if str(item.get("name") or "").strip()]
            firm_import_decision: dict[str, Any] | None = None
            if missing_firm_values and import_sources:
                source = dict(import_sources[0])
                source_project_id = str(source.get("project_id") or "")
                covered = [str(value) for value in source.get("names") or [] if str(value).strip()]
                if source_project_id and covered:
                    firm_import_decision = {
                        "subject": "value_binding_import",
                        "decision_key": source_project_id,
                        "selected_value": f"import:{source_project_id}",
                        "selected_label": f"Import {len(covered)} values from {source.get('project_name') or source_project_id}",
                        "selected_description": ", ".join(covered),
                        "selected_impact": "Copies only the reviewed missing values; existing project values are kept.",
                        "confidence": 0.3,
                        "score_margin": 0.0,
                        "recommended": True,
                        "rationale": firm_inventory_data.get("summary") or "A precedent project holds required firm values.",
                        "question": "Import the required firm values available from this precedent project?",
                        "allow_free_text": False,
                        "names": covered,
                        "alternatives": [{
                            "value": "review_individually", "label": "Review values individually",
                            "description": "Do not import now; keep each missing firm value as a review action.",
                            "impact": "Mapping continues only after the required values are provided.",
                        }],
                    }
            outcome = deepcopy(self._multi_target_outcome)
            if not specs:
                self._prepared_plan_candidate = None
                self._validated_supervisor_plan = None
                self._pending_supervisor_plan = None
                # Per-target reviews describe only the last target prepared;
                # the run reports every target instead.
                self._prepared_plan_review = {"target_table": "", "multi_target_outcome": outcome,
                                              "unresolved": [f"{item['target_table']}: {item.get('error_code') or item['status']}"
                                                             for item in needs_research]}
            plan_validation: dict[str, Any] = {}
            if specs:
                first_candidate = ready[0][1]
                combined = {
                    **first_candidate,
                    "normalized_intent": (
                        f"Create {len(specs)} draft STTM mappings for "
                        + ", ".join(spec["mapping_name"] for spec in specs)
                    ),
                    "source_preparation": specs[0]["source_preparation"],
                    "auto_map": specs[0]["auto_map"],
                    "mapping_specs": specs,
                    "dependencies": edges,
                    "decisions": [*([firm_import_decision] if firm_import_decision else []), *list({
                        (str(item.get("subject")), str(item.get("decision_key") or item.get("selected_value"))): item
                        for _target, candidate, _data in ready
                        for item in candidate.get("decisions") or [] if isinstance(item, dict)
                    }.values())],
                    "evidence_ids_used": list(dict.fromkeys(
                        evidence for _target, candidate, _data in ready
                        for evidence in candidate.get("evidence_ids_used") or []
                    )),
                    # Targets not in this plan and sources left out of a target
                    # stay visible on the approval card and in the summary.
                    "risks": list(dict.fromkeys([
                        *[str(value) for value in first_candidate.get("risks") or []],
                        *[f"{item['target_table'].rsplit('.', 1)[-1]} is not in this plan: "
                          f"{item.get('error_code') or 'needs source research'}" for item in needs_research],
                        *[f"{item['target_table'].rsplit('.', 1)[-1]}: left out {', '.join(item['join_resolution']['left_out'])} "
                          "(no verified or earlier-confirmed join); its columns need review"
                          for item in per_target if item["status"] == "ready"
                          and dict(item.get("join_resolution") or {}).get("left_out")],
                    ])),
                }
                self._prepared_plan_candidate = combined
                self._multi_target_plan_candidate = deepcopy(combined)
                self._validated_supervisor_plan = None
                self._persist_plan_state()
                if self._plan_validator is not None:
                    validation = self._plan_validator(combined)
                    plan_validation = {
                        key: validation.get(key)
                        for key in ("status", "summary", "error_code")
                        if validation.get(key) not in (None, "")
                    }
                    if validation.get("status") != "succeeded":
                        plan_validation["details"] = dict(validation.get("data") or {})
                    else:
                        # Per-target reviews describe targets now reported in
                        # needs_research; they must not steer the host toward a
                        # single-target source-research checkpoint.
                        self._prepared_plan_review = None

            self._persist_plan_state()

            def summarize() -> ToolResult:
                return ToolResult(
                    status="succeeded" if specs else "needs_input",
                    summary=(
                        f"Prepared {len(specs)} of {len(requested)} target(s) with {len(edges)} inferred "
                        f"cross-mapping dependenc{'y' if len(edges) == 1 else 'ies'}; "
                        f"{len(needs_research)} target(s) need more source research."
                    ),
                    data={
                        "per_target": per_target,
                        "ready_mappings": [
                            {"mapping_key": spec["mapping_key"], "target_table": spec["target_table"],
                             "driving_source": spec["source_preparation"].get("driving_source")}
                            for spec in specs
                        ],
                        "needs_research": [
                            {key: item.get(key) for key in ("target_table", "status", "error_code", "unresolved")}
                            for item in needs_research
                        ],
                        "dependencies": [
                            {key: edge[key] for key in ("consumer_mapping", "consumer_columns", "producer_mapping",
                                                        "producer_columns", "confidence", "evidence_id")}
                            for edge in edges
                        ],
                        "dependency_candidates": dependency_candidates[:30],
                        "plan_validation": plan_validation,
                        "next_action": (
                            "The combined plan is staged. If project_decision is needed (for example the user asked "
                            "for a new project), call validate_migration_plan with this plan plus project_decision; "
                            "then delegate to migration-workflow. Report needs_research targets and low-confidence "
                            "dependency_candidates in the final answer instead of asking about each one."
                            if plan_validation.get("status") == "succeeded" else
                            "Repair the combined plan from plan_validation.details, or research the listed targets."
                        ),
                    },
                    evidence_refs=list(dict.fromkeys(
                        evidence for _target, candidate, _data in ready
                        for evidence in candidate.get("evidence_ids_used") or []
                    )),
                    metrics={"target_count": len(requested), "ready_count": len(specs),
                             "dependency_count": len(edges)},
                )

            return self._execute(
                "prepare_multi_target_evidence", summarize,
                safe_input={"target_tables": targets, "source_tables": list(source_tables or []),
                            "sources_by_target": {key: values[:30] for key, values in explicit_sources.items()},
                            "precedent_project_ids": list(precedent_project_ids or [])},
            )

        def list_project_templates(target_database: str | None = None, target_schema: str | None = None) -> dict[str, Any]:
            """Inspect available configured templates and verified target entities."""
            return self._execute("list_project_templates", lambda: self._workbench.list_project_templates(target_database,target_schema),
                safe_input={"target_database":target_database,"target_schema":target_schema}, cache_read=True)

        def list_projects(query: str = "", limit: int = 25, offset: int = 0) -> dict[str, Any]:
            """List caller-visible migration projects for precedent and scope discovery."""
            return self._execute(
                "list_projects",
                lambda: self._workbench.list_projects(query=query, limit=limit, offset=offset) if self._workbench else ToolResult(status="failed", summary="Project discovery is unavailable.", error_code="capability_unavailable"),
                safe_input={"query":query,"limit":limit,"offset":offset},
                cache_read=True,
            )

        def search_precedents(query: str = "", source_tables: list[str] | None = None,
                              target_tables: list[str] | None = None) -> dict[str, Any]:
            """Find earlier projects to learn from: exact targets, same-named sources, or the user's words.

            Use when the user refers to earlier work ("like the Evernest migration",
            "learnings from earlier TMD mappings") or when current evidence lacks
            joins or transformations. Pass the returned project ids as
            precedent_project_ids to evidence preparation. Omitted arguments
            default only to the user's request and explicit current selections.
            """
            query, source_tables, target_tables = self._precedent_search_defaults(
                query, source_tables, target_tables
            )
            return self._execute(
                "search_precedents",
                lambda: self._workbench.search_precedents(
                    query=query, source_tables=list(source_tables or [])[:50],
                    target_tables=list(target_tables or [])[:50],
                ) if self._workbench else ToolResult(status="failed", summary="Precedent search is unavailable.",
                                                     error_code="capability_unavailable"),
                safe_input={"query": query[:500], "source_tables": list(source_tables or [])[:50],
                            "target_tables": list(target_tables or [])[:50]},
                cache_read=True,
            )

        def get_project_context(project_id: str) -> dict[str, Any]:
            """Read one project, its draft mappings, and explicitly linked precedents."""
            result = self._execute(
                "get_project_context",
                lambda: self._workbench.get_project_context(project_id) if self._workbench else ToolResult(status="failed", summary="Project context is unavailable.", error_code="capability_unavailable"),
                safe_input={"project_id": project_id},
                cache_read=True,
            )
            if result.get("status") == "succeeded":
                context = self._context_provider()
                with self._catalog_lock:
                    self._precedent_targets.update(
                        str(mapping.get("target_table") or "").strip('"').upper()
                        for mapping in dict(result.get("data") or {}).get("mappings") or []
                        if isinstance(mapping, dict)
                        and self._within_authorized_table_scope(str(mapping.get("target_table") or ""), context)
                    )
                prepared = prepare_verified_target_evidence()
                if prepared is not None:
                    result["prepared_evidence"] = {
                        "status": prepared.get("status"),
                        "summary": prepared.get("summary"),
                        "plan_validation": dict(prepared.get("data") or {}).get("plan_validation"),
                    }
            return result

        def resolve_source_scope(project_id: str | None = None, hint: str = '', database: str | None = None, schema: str | None = None) -> dict[str, Any]:
            """Resolve actual source database/schema options using project, history and published metadata. Unknown scope never means the Workbench database."""
            from app.agent_tools.source_orientation import resolve
            context = dict(self._context_provider())
            verified_targets = self._inspected_contracts & (
                self._precedent_targets | {normalize_fqn(value) for value in context.get('authorized_target_scope') or []}
            )
            if verified_targets:
                context['orientation_targets'] = sorted(verified_targets)
            def resolve_current_scope():
                result = resolve(self._workbench, context, project_id, hint, database, schema)
                if result.status == 'succeeded' and self._current_source_scopes():
                    data = dict(result.data or {})
                    choices = data.get('recommended_scopes') or [data.get('recommended_scope')]
                    current = [item for item in choices if isinstance(item, dict) and self._within_current_source_scope(
                        {'database': item.get('database'), 'schema': item.get('schema'), 'table': '_scope'})]
                    if data.get('resolution') == 'resolved' and not current:
                        data.update(resolution='unresolved', recommended_scope=None, recommended_scopes=[],
                                    historical_scope_candidates=choices)
                        result = result.model_copy(update={'data': data, 'summary': 'Historical source scope does not match the current request; continue in the requested schema.'})
                    elif current:
                        data.update(recommended_scope=current[0], recommended_scopes=current)
                        result = result.model_copy(update={'data': data})
                return result
            return self._execute('resolve_source_scope', resolve_current_scope,
                safe_input={'project_id':project_id,'hint':hint,'database':database,'schema':schema,
                            'verified_targets': sorted(verified_targets)}, cache_read=True)

        def read_mapping_graph(project_id: str, sttm_id: str, section: str = 'summary', offset: int = 0, limit: int = 20) -> dict[str, Any]:
            """Read saved source/target/driver/CTE/join/filter evidence without preparation. Use returned section names for complete bounded pages."""
            from app.agent_tools.source_orientation import mapping_graph
            result=self._execute('read_mapping_graph',lambda: mapping_graph(self._workbench, project_id, sttm_id, section, offset, limit),
                safe_input={'project_id':project_id,'sttm_id':sttm_id,'section':section,'offset':offset,'limit':limit}, cache_read=True)
            data=dict(result.get('data') or {})
            if data.get('sources') and data.get('sources_complete',True):
                result['next_tool']={'name':'inspect_table_contracts_batch','arguments':{'table_fqns':[
                    *[normalize_fqn(value) for value in data['sources']], data.get('target_table')]}}
            prepared=prepare_verified_target_evidence()
            if prepared is not None:result['prepared_evidence']=prepared
            return result

        def read_mapping_definition(project_id: str, sttm_id: str) -> dict[str, Any]:
            """Read a known project's mapping SQL for explanations/follow-ups, without a migration plan.
            Supply IDs from project context or the user's current workspace. Historical status remains explicit.
            """
            return self._execute('read_mapping_definition', lambda: self._workbench.read_mapping_definition(project_id, sttm_id)
                if self._workbench else ToolResult(status='failed', summary='Mapping reads are unavailable.', error_code='capability_unavailable'),
                safe_input={'project_id':project_id,'sttm_id':sttm_id}, cache_read=True)

        def inspect_precedent_mapping(sttm_id: str) -> dict[str, Any]:
            """Inspect active source, join and CTE lineage of a precedent found in this run.

            Allowed for exact-target precedents and for output-equivalent
            precedents (older mappings whose SQL produces this target's columns).
            """
            review = dict(self._prepared_plan_review or {})
            target = str(review.get("target_table") or "").strip('"').upper()
            allowed_ids = {
                str(item.get("sttm_id") or "")
                for item in review.get("precedents") or [] if isinstance(item, dict)
            }
            equivalent_ids = {
                str(item.get("sttm_id") or "")
                for item in dict(review.get("research_summary") or {}).get("output_equivalent_precedents") or []
                if isinstance(item, dict)
            }
            context = self._context_provider()
            if not target or sttm_id not in allowed_ids | equivalent_ids or not self._within_authorized_table_scope(target, context):
                return ToolResult(status="denied", summary="This mapping was not found as a precedent for the current target in this run.", error_code="precedent_out_of_scope").model_dump(mode="json")
            output_equivalent = sttm_id in equivalent_ids and sttm_id not in allowed_ids
            result = self._execute(
                "inspect_precedent_mapping",
                lambda: self._workbench.inspect_precedent_mapping(
                    sttm_id, target, output_equivalent=output_equivalent,
                    requested_text=str(context.get("prompt") or ""),
                    selected_scope=list(context.get("authorized_source_scope") or []),
                ) if self._workbench else ToolResult(status="failed", summary="Precedent inspection is unavailable.", error_code="capability_unavailable"),
                safe_input={"sttm_id": sttm_id, "target_table": target}, cache_read=True,
            )
            # Counterpart tables were found by a catalog query under the
            # caller's role, so they are verified candidates for inspection.
            found = [str(item.get("current_table") or "").upper()
                     for entry in dict(result.get("data") or {}).get("current_schema_counterparts") or []
                     for item in [*(entry.get("identical") or []), *(entry.get("different_columns") or [])]]
            with self._catalog_lock:
                self._catalog_candidates.update(
                    table for table in found if table.count(".") == 2 and self._within_authorized_table_scope(table, context))
            return result

        def validate_migration_plan(plan: dict[str, Any]) -> dict[str, Any]:
            """Validate and stage an evidence-backed plan before draft execution.

            auto_map.mapping_evidence must contain a complete candidate for
            each target column: {"target_column": "ID", "source_columns":
            ["DB.SCHEMA.SOURCE.ID"], "mapping_mode": "direct"}. Classifications
            alone do not establish candidate coverage. Use only verified columns.
            execution_steps must include an SQL step with query_kind="mapping",
            "derived_source", "explain", "preview", or "reconciliation". Set sql
            to the exact known SQL, or dynamic_sql=true ONLY when specialist
            output after approval determines it. A SQL step example is
            {"sequence": 2, "title": "Compile mapping", "description": "Compile
            the approved rules", "phase": "validation", "query_kind": "mapping",
            "dynamic_sql": true, "runs_before_approval": false,
            "runs_after_approval": true}. Phase alone does not set query_kind.
            """
            try:
                plan_input = self._materialize_plan_submission(dict(plan or {}))
            except ValueError as exc:
                return ToolResult(status='needs_input',summary=str(exc),error_code='prepared_plan_changed',
                                  data={'prepared_plan_ref':self._prepared_plan_reference()}).model_dump(mode='json')
            normalized_intent = str(plan_input.get("normalized_intent") or "").strip()
            source_preparation = dict(plan_input.get("source_preparation") or {})
            auto_map = dict(plan_input.get("auto_map") or {})
            raw_specs = [dict(item) for item in plan_input.get("mapping_specs") or [] if isinstance(item, dict)]
            if raw_specs:
                # A multi-target plan may omit the top-level single-target
                # fields; they mirror the first mapping for legacy consumers.
                first_spec = raw_specs[0]
                if not source_preparation:
                    source_preparation = dict(first_spec.get("source_preparation") or {})
                    source_preparation.setdefault("target_table", first_spec.get("target_table"))
                if not auto_map and isinstance(first_spec.get("auto_map"), dict):
                    auto_map = dict(first_spec["auto_map"])
                first_prepared = self._prepared_plan_candidates.get(
                    str(first_spec.get("target_table") or "").strip('"').upper()
                )
                if first_prepared is not None and not (self._prepared_plan_candidate or {}).get("mapping_specs"):
                    self._prepared_plan_candidate = dict(first_prepared)
            project_decision = dict(plan_input.get("project_decision") or {})
            decisions = list(plan_input.get("decisions") or [])
            execution_steps = list(plan_input.get("execution_steps") or [])
            recommend_plan_review = bool(plan_input.get("recommend_plan_review", False))
            plan_review_reason = str(plan_input.get("plan_review_reason") or "").strip()
            evidence_ids_used = list(
                plan_input.get("evidence_ids_used")
                or plan_input.get("evidence_refs")
                or []
            )
            if not normalized_intent:
                return ToolResult(
                    status="needs_input",
                    summary="The migration plan must describe its normalized intent.",
                    data={"validation_errors": [{
                        "path": "normalized_intent",
                        "message": "Provide a concise business outcome for the plan.",
                    }]},
                    error_code="invalid_plan_contract",
                ).model_dump(mode="json")
            context = self._context_provider()
            from app.agent_tools.workbench_knowledge import explicit_new_project_request
            prompt = str(context.get("prompt") or "")
            if explicit_new_project_request(prompt):
                named = re.search(
                    r"""\bnew\s+(?:[\w-]+\s+){0,4}project\s+(?:called|named)\s+["']?([^"'.;\n]+?)"""
                    r"""(?=["'.;]|\s+(?:for|and|with|using)\s+|$)""", prompt, re.I,
                )
                project_name = (
                    (named[1].strip() if named else None) or project_decision.get("project_name")
                    or "Deep Agent migration"
                )
                project_decision.update(operation="create", project_id=None, force_new=True,
                                        project_name=project_name[:255])
            elif context.get("project_id"):
                project_decision.update(
                    operation="reuse", project_id=str(context["project_id"]), force_new=False,
                )
                if project_decision.get("name_source") == "host_default":
                    project_decision.pop("project_name", None)
            else:
                project_decision["force_new"] = False
            normalized_source = dict(source_preparation or {})
            for alias, canonical in {
                "driving_table": "driving_source",
                "target": "target_table",
                "joins": "relationships",
                "ctes": "derived_sources",
                "selected_columns": "selected_columns_by_table",
                "group_by": "grouping",
                "aggregations": "aggregation",
                "order_by": "sorting",
            }.items():
                if canonical not in normalized_source and alias in normalized_source:
                    normalized_source[canonical] = normalized_source.pop(alias)

            normalized_source = _normalize_source_preparation(normalized_source, prompt=str(context.get("prompt") or ""),
                prepared_driver=dict((self._prepared_plan_candidate or {}).get('source_preparation') or {}).get('driving_source'),
                prepared_source=dict((self._prepared_plan_candidate or {}).get('source_preparation') or {}))
            from app.agent_tools.cte_join_bindings import resolve_passthrough_joins
            prepared = dict((self._prepared_plan_candidate or {}).get("source_preparation") or {})
            previous_tables = list(dict.fromkeys(filter(None, [
                normalize_fqn(prepared.get("driving_source")),
                *(normalize_fqn(table) for table in prepared.get("supporting_sources") or []),
            ])))
            if normalized_source.get("derived_sources") and previous_tables:
                from sqlglot.errors import SqlglotError

                from app.core.sql_execution_guard import validate_relations

                planned = {normalize_fqn(normalized_source.get("driving_source")),
                           *(normalize_fqn(table) for table in normalized_source.get("supporting_sources") or [])}
                derived_names = {normalize_fqn(cte.get("name")) for cte in normalized_source["derived_sources"]}
                physical = planned - derived_names
                inferred = []
                allowed_functions = set(getattr(getattr(self._workbench, "_settings", None),
                                                "migration_agent_sql_allowed_functions", []) or [])
                for cte in normalized_source["derived_sources"]:
                    sql = str(cte.get("sql") or cte.get("sql_text") or cte.get("sql_outline") or "").strip()
                    if sql:
                        cte["sql"] = sql
                    try:
                        inferred.extend(validate_relations(sql, set(previous_tables),
                                                            allowed_functions=allowed_functions))
                    except (ValueError, PermissionError, SqlglotError):
                        continue  # Full derived SQL validation reports the error below.
                if inferred and physical <= set(previous_tables):
                    physical.update(inferred)
                    requested_driver = normalize_fqn(normalized_source.get("driving_source"))
                    if requested_driver in derived_names:
                        normalized_source["driving_source"] = previous_tables[0]
                        physical.add(previous_tables[0])
                        for cte in normalized_source["derived_sources"]:
                            if normalize_fqn(cte.get("name")) == requested_driver:
                                cte["is_driving_source"] = True
                    normalized_source["supporting_sources"] = [
                        table for table in previous_tables if table in physical
                        and table != normalize_fqn(normalized_source.get("driving_source"))
                    ]
            normalized_source['relationships'] = self._merge_join_evidence(
                resolve_passthrough_joins(normalized_source, normalized_source.get('relationships') or [], keep_derived=True))
            normalized_auto_map = dict(auto_map or {})
            if not raw_specs and (name := str(plan_input.get("mapping_name") or normalized_auto_map.get("mapping_name") or "").strip()):
                normalized_auto_map["requested_mappings"] = [name]
            prepared_rows = ((self._prepared_plan_candidate or {}).get("auto_map") or {}).get("mapping_evidence") or []
            prepared_rows = {json.dumps(row, sort_keys=True, default=str) for row in prepared_rows
                             if row.get("verified_recipe")}
            normalized_auto_map["mapping_evidence"] = _normalize_mapping_evidence([
                row if not isinstance(row, dict) or json.dumps(row, sort_keys=True, default=str) in prepared_rows
                else {key: value for key, value in row.items() if key != "verified_recipe"}
                for row in normalized_auto_map.get("mapping_evidence") or []
            ])
            if "requested_mappings" not in normalized_auto_map and "mappings" in normalized_auto_map:
                normalized_auto_map["requested_mappings"] = normalized_auto_map.pop("mappings")
            raw_classifications = dict(
                normalized_auto_map.get("mapping_classifications")
                or normalized_auto_map.get("classifications")
                or {}
            )
            classification_aliases = {
                "lookup": "direct",
                "transformation": "derived",
                "transform": "derived",
                "calculated": "derived",
                "concatenation": "derived",
                "boolean_conversion": "derived",
                "many-to-one": "many_to_one",
                "many to one": "many_to_one",
            }
            normalized_auto_map["mapping_classifications"] = {
                str(key): classification_aliases.get(str(value).strip().lower(), str(value).strip().lower())
                for key, value in raw_classifications.items()
            }
            normalized_auto_map.pop("classifications", None)

            phase_aliases = {
                "planning": "plan_analysis",
                "analysis": "plan_analysis",
                "discovery": "plan_analysis",
                "execution": "draft_execution",
                "draft": "draft_execution",
                "sql_validation": "validation",
                "optimization": "validation",
                "reconciliation": "validation",
                "results": "delivery",
            }
            query_aliases = {
                "sql": "mapping",
                "contract": "metadata",
                "profiling": "profile",
                "join": "join_check",
                "cte": "derived_source",
                "validate": "explain",
                "optimize": "explain",
                "reconcile": "reconciliation",
            }
            normalized_steps: list[dict[str, Any]] = []
            for index, raw_step in enumerate(execution_steps or [], start=1):
                step = dict(raw_step or {})
                step.setdefault("sequence", step.pop("step", index))
                step.setdefault("title", step.pop("name", f"Migration step {index}"))
                step.setdefault("description", step.pop("action", step["title"]))
                raw_phase = str(step.get("phase") or step.pop("stage", "draft_execution")).strip().lower()
                step["phase"] = phase_aliases.get(raw_phase, raw_phase)
                raw_query = str(step.get("query_kind") or step.pop("query_type", "none")).strip().lower()
                step["query_kind"] = query_aliases.get(raw_query, raw_query)
                normalized_steps.append(step)

            normalized_decisions: list[dict[str, Any]] = []
            for raw_decision in decisions or []:
                decision = dict(raw_decision or {})
                subject = str(decision.get("subject") or "").strip().lower()
                decision["subject"] = {"cte": "derived_source", "driving_source": "source", "driving_table": "source",
                                       "join_design": "join", "relationship": "join", "firm_value": "value_binding"}.get(subject, subject)
                if decision["subject"] == "source" and not decision.get("alternatives") and not decision.get("allow_free_text"):
                    decision["selected_value"] = _canonical_source_decision(str(decision.get("selected_value") or ""), normalized_source)
                decision.setdefault("confidence", 0.5)
                decision.setdefault("rationale", "Selected from verified migration evidence.")
                normalized_decisions.append(decision)

            try:
                source_spec = SourcePreparationSpecV1.model_validate(normalized_source)
                auto_map_spec = AutoMapExecutionSpecV1.model_validate(normalized_auto_map)
                decision_specs = [PlanDecisionV1.model_validate(value) for value in normalized_decisions]
                step_specs = [PlanExecutionStepV1.model_validate(value) for value in normalized_steps]
                project_decision = ProjectDecisionV1.model_validate(project_decision).model_dump(
                    mode="json", exclude_defaults=True
                ) if project_decision else {}
            except ValidationError as exc:
                return ToolResult(
                    status="needs_input",
                    summary="The migration plan has fields that do not match the governed plan contract.",
                    data={
                        "validation_errors": [
                            {"path": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
                            for error in exc.errors(include_url=False, include_input=False)[:12]
                        ],
                        "allowed_mapping_classifications": [
                            "direct", "many_to_one", "derived", "constant", "excluded", "unresolved"
                        ],
                    },
                    error_code="invalid_plan_contract",
                ).model_dump(mode="json")
            if len({step.sequence for step in step_specs}) != len(step_specs):
                return ToolResult(status="needs_input", summary="Every execution step needs a unique sequence number.", error_code="duplicate_plan_step").model_dump(mode="json")
            if (
                str(context.get("effective_run_mode") or context.get("requested_run_mode") or "").casefold()
                == "plan"
                and not any(
                    str(step.sql or "").strip() or step.dynamic_sql
                    for step in step_specs
                    if step.query_kind in {"derived_source", "mapping", "explain", "preview", "reconciliation"}
                )
            ):
                return ToolResult(
                    status="needs_input",
                    summary="A Plan-mode approval must include proposed SQL or identify the query as dynamic.",
                    data={"validation_errors": [{
                        "path": "execution_steps",
                        "message": "Set query_kind on the SQL step as well as sql or dynamic_sql. Phase does not imply query_kind. Use dynamic_sql only when specialist output after approval determines the query.",
                        "required_query_kinds": ["derived_source", "mapping", "explain", "preview", "reconciliation"],
                    }]},
                    error_code="planned_sql_required",
                ).model_dump(mode="json")
            known_tables = {
                normalize_fqn(value)
                for value in [
                    *(context.get("authorized_source_scope") or []),
                    *(context.get("authorized_target_scope") or []),
                    *self._catalog_candidates,
                ]
                if len(identifier_parts(value)) == 3
            }
            referenced = [
                value for value in [
                    source_spec.driving_source,
                    *source_spec.supporting_sources,
                    source_spec.target_table,
                ] if value
            ]
            from app.agent_tools.workbench_knowledge import exclusive_source_scope, explicit_mapping_selection
            selection = (explicit_mapping_selection(context)
                         or dict((self._prepared_plan_candidate or {}).get('mapping_selection') or {}))
            def requested_mapping_issue(source, auto_map, requested, target=None):
                if not requested:
                    return None
                if any(normalize_fqn(value) != normalize_fqn(requested.get('target_table'))
                       for value in [target or source.get('target_table'), source.get('target_table')]
                       if value):
                    return ToolResult(status='needs_input', summary='The plan target differs from the explicit mapping request.',
                                      error_code='requested_target_mismatch').model_dump(mode='json')
                requested_columns = {tuple(identifier_parts(value)) for value in requested.get('target_columns') or []}
                if requested_columns and {(value,) for value in auto_map.get('target_columns') or []} != requested_columns:
                    return ToolResult(status='needs_input', summary='The plan columns differ from the requested field subset.',
                                      error_code='target_contract_mismatch').model_dump(mode='json')
                if requested.get('field_rule_only') and any(source.get(key) for key in (
                        'relationships', 'derived_sources', 'filters', 'precedent_reference')):
                    return ToolResult(status='needs_input', summary='The requested field-rule subset excludes migration joins, CTEs and population filters.',
                                      error_code='requested_mapping_scope_mismatch').model_dump(mode='json')
                selected_sources = {normalize_fqn(value) for value in requested.get('source_tables') or []}
                actual_sources = {normalize_fqn(value) for value in [
                    source.get('driving_source'), *(source.get('supporting_sources') or []),
                    *(table for derived in source.get('derived_sources') or []
                      for table in derived.get('base_source_tables') or []),
                ] if value}
                if selected_sources and not actual_sources.issubset(selected_sources):
                    return ToolResult(status='needs_input', summary='The plan must use only the selected sources requested by the user.',
                                      error_code='exclusive_source_scope').model_dump(mode='json')
                return None

            selection_issue = requested_mapping_issue(
                source_spec.model_dump(mode='json'), auto_map_spec.model_dump(mode='json'), selection)
            if selection_issue:
                return selection_issue
            exclusive_sources = exclusive_source_scope(context)
            proposed_sources = {normalize_fqn(value) for value in [source_spec.driving_source, *source_spec.supporting_sources] if value}
            if exclusive_sources and not proposed_sources.issubset(exclusive_sources):
                return ToolResult(
                    status="needs_input", summary="The plan must use only the selected sources requested by the user.",
                    data={"validation_errors": [f"Keep source bindings within {', '.join(sorted(exclusive_sources))}."]},
                    error_code="exclusive_source_scope",
                ).model_dump(mode="json")
            unknown = sorted({value for value in referenced if normalize_fqn(value) not in known_tables})
            if unknown:
                return ToolResult(
                    status="needs_input",
                    summary="The plan references tables that were not authorized or verified in this run.",
                    data={"unknown_tables": unknown},
                    error_code="unverified_plan_selection",
                ).model_dump(mode="json")
            if not source_spec.driving_source:
                return ToolResult(
                    status="needs_input",
                    summary="A migration plan must select one verified driving source.",
                    error_code="driving_source_required",
                ).model_dump(mode="json")
            if not source_spec.target_table and not context.get("authorized_target_scope"):
                return ToolResult(
                    status="needs_input",
                    summary="A migration plan must select a verified target contract.",
                    error_code="target_required",
                ).model_dump(mode="json")
            if getattr(self._execute_depth,"model_plan_submission",False):
                self._pending_supervisor_plan={**deepcopy(plan_input),
                    "source_preparation":source_spec.model_dump(mode="json"),
                    "auto_map":auto_map_spec.model_dump(mode="json")}
                self._persist_plan_state()
            prepared_source = dict((self._prepared_plan_candidate or {}).get("source_preparation") or {})
            if prepared_source:
                prepared_tables = {
                    normalize_fqn(value)
                    for value in [prepared_source.get("driving_source"), *(prepared_source.get("supporting_sources") or [])]
                    if value
                }
                planned_tables = {
                    normalize_fqn(value)
                    for value in [source_spec.driving_source, *source_spec.supporting_sources]
                    if value
                }
                derived_revision = bool(source_spec.derived_sources) and planned_tables < prepared_tables
                if (planned_tables != prepared_tables and not derived_revision
                        or normalize_fqn(prepared_source.get("driving_source")) != normalize_fqn(source_spec.driving_source)):
                    return ToolResult(
                        status="needs_input",
                        summary="The selected source graph changed after evidence preparation; refresh current semantic and lineage evidence for this selection.",
                        data={
                            "validation_errors": [
                                f"Prepared physical sources: {', '.join(sorted(prepared_tables))}.",
                                f"Submitted physical sources: {', '.join(sorted(planned_tables))}.",
                                "When adding a CTE, keep its physical input tables in the source graph. "
                                "For a deliberate change in physical inputs, prepare evidence for the new selection first.",
                            ],
                            "prepared_sources": sorted(prepared_tables), "planned_sources": sorted(planned_tables),
                        },
                        error_code="source_graph_evidence_stale",
                    ).model_dump(mode="json")

                def join_identity(value: dict[str, Any]) -> tuple[Any, ...]:
                    return self._join_identity(value)

                prepared_joins = {join_identity(item) for item in prepared_source.get("relationships") or []
                                  if isinstance(item, dict)}
                unsupported_joins = [item for item in source_spec.relationships
                                     if join_identity(item) not in prepared_joins]
                # A derived edge is checked against its declared output below
                # and reconciled against the actual SELECT during source preparation.
                derived_join = lambda item: any(item.get(field) for field in ("left_relation_override", "right_relation_override"))
                if any(derived_join(item) and (item.get("literal_filters") or item.get("normalized_lookup_alternative"))
                       for item in source_spec.relationships):
                    return ToolResult(status="needs_input",
                        summary="Put lookup filters or normalized keys in the derived SELECT before joining.",
                        error_code="derived_join_contract_invalid").model_dump(mode="json")
                unsupported_joins = [item for item in unsupported_joins if not derived_join(item)]
                if unsupported_joins and callable(getattr(self._workbench, 'verify_proposed_relationships', None)):
                    # Verify a model-authored path in the same bounded read-only
                    # capability. Do not force an extra model turn merely to
                    # certify that its joins were already supplied to the host.
                    checked = verify_proposed_relationships(unsupported_joins)
                    if checked.get('status') == 'succeeded':
                        verified_source = dict((self._prepared_plan_candidate or {}).get('source_preparation') or {})
                        verified_keys = {join_identity(item) for item in verified_source.get('relationships') or []}
                        unsupported_joins = [item for item in unsupported_joins if join_identity(item) not in verified_keys]
                if unsupported_joins:
                    return ToolResult(
                        status="needs_input",
                        summary="The plan includes joins that were not verified in the current semantic evidence package.",
                        data={"unverified_join_count": len(unsupported_joins),
                              "next_action": "verify_proposed_relationships_then_submit_current_reference"},
                        error_code="unverified_plan_relationship",
                    ).model_dump(mode="json")
            from app.agent_tools.source_readiness import disconnected_plan_sources
            disconnected = disconnected_plan_sources(
                source_spec.driving_source, source_spec.supporting_sources, source_spec.relationships,
                source_spec.derived_sources,
            )
            if not disconnected:
                source_spec.unresolved_items = [issue for issue in source_spec.unresolved_items
                    if not issue.startswith("Current relationship evidence has no join path")]
            if source_spec.unresolved_items:
                return ToolResult(status="needs_input",
                    summary="Source design has unresolved evidence; investigate before draft execution.",
                    data={"unresolved": source_spec.unresolved_items, "next_action": "research_source_design"},
                    error_code="source_design_incomplete").model_dump(mode="json")
            plan_review_mode = str(context.get("effective_run_mode") or context.get("requested_run_mode") or "").casefold() == "plan"
            unresolved_bindings = [
                binding.name for binding in source_spec.value_bindings
                if binding.resolution_status != "resolved" or not binding.resolved_value
            ]
            pending_binding_decisions = {
                decision.decision_key for decision in decision_specs
                if decision.subject == "value_binding" and (decision.alternatives or decision.allow_free_text) and decision.question
            }
            if plan_review_mode and any(name not in pending_binding_decisions for name in unresolved_bindings):
                return ToolResult(
                    status="needs_input",
                    summary="Firm-specific values require current-project evidence or an explicit user decision before plan approval.",
                    data={"unresolved_value_bindings": unresolved_bindings,
                          "next_action": "ask_evidence_backed_value_questions"},
                    error_code="value_bindings_unresolved",
                ).model_dump(mode="json")
            target_columns = {str(value).upper() for value in auto_map_spec.target_columns}
            prepared_targets = {
                str(value).upper() for value in
                ((self._prepared_plan_candidate or {}).get("auto_map") or {}).get("target_columns") or []
            }
            if plan_review_mode and prepared_targets and target_columns != prepared_targets:
                return ToolResult(
                    status="needs_input",
                    summary="The plan target columns no longer match the verified target contract; refresh the evidence package.",
                    data={"missing": sorted(prepared_targets - target_columns),
                          "unexpected": sorted(target_columns - prepared_targets)},
                    error_code="target_contract_mismatch",
                ).model_dump(mode="json")
            selected_tables = {normalize_fqn(value) for value in [source_spec.driving_source, *source_spec.supporting_sources] if value}
            from app.agent_tools.source_readiness import declared_derived_bindings, proposal_reference_in_scope, resolve_proposal_reference
            try:
                derived_bindings = declared_derived_bindings(source_spec.derived_sources,
                    {normalize_fqn(value) for value in [source_spec.driving_source, *source_spec.supporting_sources] if value},
                    set(getattr(getattr(self._workbench, '_settings', None), 'migration_agent_sql_allowed_functions', []) or []),
                    verified_source_columns=(self._workbench.plan_source_columns(selected_tables)
                        if callable(getattr(self._workbench,'plan_source_columns',None)) else {}))
            except (ValueError, PermissionError) as error:
                return ToolResult(status='needs_input', summary='The planned CTE output contract needs correction.',
                    data={'validation_errors': [str(error)], 'next_action': 'repair_derived_source_definition'},
                    error_code='derived_output_contract_invalid').model_dump(mode='json')
            for relation in source_spec.relationships:
                for side in ("left", "right"):
                    if normalize_fqn(relation.get(f"{side}_table")) not in selected_tables:
                        return ToolResult(status="needs_input",
                            summary="The join references a table outside the current physical source selection.",
                            error_code="join_source_scope_mismatch").model_dump(mode="json")
                    if derived := relation.get(f"{side}_relation_override"):
                        keys = [normalize_fqn(item.get(f"{side}_column")) for item in relation.get("conditions") or []]
                        if not keys or any(f"{normalize_fqn(derived)}.{key}" not in derived_bindings for key in keys):
                            return ToolResult(status="needs_input",
                                summary="The derived join must use columns emitted by its verified CTE.",
                                error_code="derived_join_key_invalid").model_dump(mode="json")
            covered_columns: set[str] = set()
            for item in auto_map_spec.mapping_evidence:
                if not isinstance(item, dict):
                    continue
                target_column = str(item.get("target_column") or "").upper()
                columns = [str(value) for value in item.get("source_columns") or []]
                resolved_columns=[resolve_proposal_reference(reference,selected_tables,derived_bindings) for reference in columns]
                in_scope=all(reference is not None for reference in resolved_columns)
                if in_scope:
                    item["source_columns"]=list(dict.fromkeys(resolved_columns))
                is_constant = str(item.get("mapping_mode") or "").lower() in {"constant", "attribute"}
                has_value = item.get("constant_value") is not None or any(
                    target_column in {value.upper() for value in binding.target_columns}
                    for binding in source_spec.value_bindings
                )
                if target_column in target_columns and in_scope and (columns or (is_constant and has_value)):
                    covered_columns.add(target_column)
            missing_coverage = sorted(target_columns - covered_columns)
            if plan_review_mode and (not target_columns or (missing_coverage and (
                not auto_map_spec.allow_partial_coverage or not covered_columns
            ))):
                return ToolResult(
                    status="needs_input",
                    summary="The plan needs at least one in-scope mapping candidate. Set allow_partial_coverage to present the remaining columns explicitly for review.",
                    data={"uncovered_target_columns": missing_coverage or ["target contract missing"],
                          "covered_count": len(covered_columns), "target_count": len(target_columns),
                          "expected_candidate_format": {"target_column": "TARGET_COLUMN", "source_columns": ["DATABASE.SCHEMA.TABLE.COLUMN"], "mapping_mode": "direct"}},
                    error_code="mapping_plan_incomplete",
                ).model_dump(mode="json")
            # A repaired plan supersedes its earlier missing-column inventory.
            # Do not keep showing all targets as evidence gaps after their
            # current, scoped candidates have actually been supplied.
            auto_map_spec.evidence_gaps = sorted(
                {gap for gap in auto_map_spec.evidence_gaps if gap.upper() not in covered_columns}
                | set(missing_coverage))
            auto_map_spec.expected_coverage = len(covered_columns) / len(target_columns) if target_columns else 0.0
            if missing_coverage:
                auto_map_spec.mapping_classifications.update({column: "unresolved" for column in missing_coverage})
            verified_precedent = False
            if source_spec.precedent_reference:
                candidate_source = (self._prepared_plan_candidate or {}).get("source_preparation") or {}
                verified_precedent = (
                    SourcePreparationSpecV1.model_validate(candidate_source).model_dump(mode="json")
                    == source_spec.model_dump(mode="json")
                )
                if not verified_precedent:
                    return ToolResult(
                        status="denied",
                        summary="Completed-precedent reuse must match the exact host-retrieved source plan.",
                        error_code="precedent_plan_changed",
                    ).model_dump(mode="json")
            if source_spec.supporting_sources and not source_spec.relationships and not source_spec.derived_sources and not verified_precedent:
                return ToolResult(
                    status="needs_input",
                    summary="Every multi-source plan must include verified join definitions.",
                    error_code="join_definitions_required",
                ).model_dump(mode="json")
            if source_spec.supporting_sources and not verified_precedent:
                if disconnected:
                    return ToolResult(
                        status="needs_input",
                        summary="Some selected sources have no verified join path to the driving source.",
                        data={"unresolved": [
                            f"Source has no verified join path to {source_spec.driving_source}: {table}"
                            for table in disconnected
                        ], "disconnected_sources": disconnected},
                        error_code="join_graph_incomplete",
                    ).model_dump(mode="json")
            prepared_join_decisions = {
                str(item.get("decision_key") or ""): item
                for item in (self._prepared_plan_candidate or {}).get("decisions") or []
                if isinstance(item, dict) and item.get("subject") == "join"
            }
            for decision in decision_specs:
                if decision.subject != "join" or not decision.alternatives:
                    continue
                prepared = prepared_join_decisions.get(str(decision.decision_key or ""))
                if prepared is None or decision.selected_value != prepared.get("selected_value") or (
                    decision.alternatives != prepared.get("alternatives")
                ):
                    return ToolResult(
                        status="denied",
                        summary="Join choices must match the current host-verified relationship alternatives.",
                        error_code="unverified_join_choice",
                    ).model_dump(mode="json")
            missing_derived_sql = [
                str(item.get("name") or item.get("id") or "derived source")
                for item in source_spec.derived_sources
                if not str(item.get("sql") or item.get("sql_outline") or "").strip()
            ]
            if missing_derived_sql:
                return ToolResult(
                    status="needs_input",
                    summary="Every proposed derived source must contain executable SELECT/CTE SQL.",
                    data={"missing_sql": missing_derived_sql},
                    error_code="derived_source_sql_required",
                ).model_dump(mode="json")
            for step in step_specs:
                sql = str(step.sql or "").strip().rstrip(";")
                if not sql:
                    continue
                without_literals = re.sub(r"'(?:''|[^'])*'", "''", sql)
                if ";" in sql or not re.match(
                    r"^(?:SELECT|WITH|SHOW|DESC(?:RIBE)?|EXPLAIN)\b",
                    without_literals,
                    flags=re.IGNORECASE,
                ):
                    return ToolResult(
                        status="denied",
                        summary="A planned query is outside the read-only Snowflake sandbox.",
                        data={"sequence": step.sequence},
                        error_code="unsafe_planned_query",
                    ).model_dump(mode="json")
            for decision_model in decision_specs:
                decision = decision_model.model_dump(mode="json")
                from app.agent_runs.question_policy import question_issues
                thresholds = getattr(self._workbench, 'decision_thresholds', None)
                minimums = thresholds() if callable(thresholds) else (.75, .15)
                issues = question_issues(decision, *minimums)
                if issues:
                    return ToolResult(status='needs_input',
                        summary='Ask only if this choice blocks the plan. Apply any provisional default supplied by the user; otherwise repair the options or record the missing input as a dependency.',
                        data={'decision_subject': decision['subject'], 'validation_errors': issues,
                              'next_action': 'research_evidence_backed_options_or_record_dependency'},
                        error_code='question_options_incomplete').model_dump(mode='json')
                values = [
                    str(decision.get("selected_value") or ""),
                    *[
                        str(option.get("value") or option.get("selected_value") or "")
                        for option in decision.get("alternatives") or []
                        if isinstance(option, dict)
                    ],
                ]
                if str(decision.get("subject") or "") in {"source", "target"}:
                    unverified_options = [
                        value for value in values
                        if value and normalize_fqn(value) not in known_tables
                    ]
                    if unverified_options:
                        return ToolResult(
                            status="needs_input",
                            summary="A source or target decision must select an exact verified table. Use subject population for row-retention decisions, and omit decisions when no business ambiguity exists.",
                            data={"decision_subject": decision.get('subject'), "unknown_tables": unverified_options,
                                  "verified_tables": sorted(known_tables), "next_action": "repair_decision_subject_or_table_identity"},
                            error_code="unverified_choice",
                        ).model_dump(mode="json")
            from app.agent_runs.contracts import MappingExecutionSpec
            from app.migration_workflow.scheduler import Dependency
            mapping_specs = [MappingExecutionSpec.model_validate(item).model_dump(mode="json") for item in plan_input.get("mapping_specs", [])]
            for spec in mapping_specs:
                for row in (spec.get("auto_map") or {}).get("mapping_evidence") or []:
                    row.pop("verified_recipe", None)
            dependencies = [Dependency.model_validate(item).model_dump(mode="json") for item in plan_input.get("dependencies", [])]
            for spec in mapping_specs:
                prepared_spec = self._prepared_plan_candidates.get(str(spec['target_table']).strip('"').upper()) or {}
                # Execution prefers per-mapping auto_map; only an absent/None spec
                # falls back to the top-level map. An empty target list means all fields.
                selection_issue = requested_mapping_issue(
                    spec['source_preparation'], spec.get('auto_map') or auto_map_spec.model_dump(mode='json'),
                    selection or prepared_spec.get('mapping_selection') or {}, spec['target_table'])
                if selection_issue:
                    selection_issue['data'] = {**(selection_issue.get('data') or {}), 'mapping_key': spec['mapping_key']}
                    return selection_issue
                tables = [spec["target_table"], spec["source_preparation"].get("driving_source"), *spec["source_preparation"].get("supporting_sources", [])]
                if exclusive_sources and any(normalize_fqn(table) not in exclusive_sources for table in tables[1:] if table):
                    return ToolResult(status="denied", summary="A mapping spec adds sources beyond the requested selection.",
                                      error_code="exclusive_source_scope").model_dump(mode="json")
                if any(normalize_fqn(table) not in known_tables for table in tables if table):
                    return ToolResult(status="denied", summary="Mapping scope contains undiscovered tables", error_code="unverified_mapping_scope").model_dump(mode="json")
            if mapping_specs:
                spec_issues = self._mapping_spec_issues(mapping_specs, dependencies)
                if spec_issues:
                    return ToolResult(
                        status="needs_input",
                        summary="Some mapping specs are not supported by their own prepared evidence.",
                        data={
                            "mapping_spec_issues": spec_issues[:12],
                            "next_action": (
                                "Repair each listed spec from that target's prepared evidence, or remove it from "
                                "mapping_specs (and its dependencies) and report it as a target needing research. "
                                "The remaining mappings can proceed."
                            ),
                        },
                        error_code="mapping_spec_invalid",
                    ).model_dump(mode="json")
            plan = {
                "mapping_specs": mapping_specs,
                "dependencies": dependencies,
                "normalized_intent": normalized_intent.strip(),
                "project_decision": project_decision,
                "source_preparation": source_spec.model_dump(mode="json"),
                "auto_map": auto_map_spec.model_dump(mode="json"),
                "decisions": [value.model_dump(mode="json") for value in decision_specs],
                "execution_steps": [value.model_dump(mode="json") for value in sorted(step_specs, key=lambda item: item.sequence)],
                "recommend_plan_review": bool(recommend_plan_review),
                "plan_review_reason": plan_review_reason,
                "evidence_ids_used": list(dict.fromkeys(evidence_ids_used or [])),
                "risks": [str(value)[:300] for value in plan_input.get("risks") or [] if str(value).strip()][:20],
                "_deep_supervisor_validated": True,
                "_discovered_catalog_tables": sorted(self._catalog_candidates),
            }
            facts = list((self._prepared_plan_candidate or {}).get("attachment_facts") or [])
            for prepared in self._prepared_plan_candidates.values():
                facts.extend(prepared.get("attachment_facts") or [])
            request = str(context.get("prompt") or "")
            if facts:
                plan["evidence_ids_used"] = list(dict.fromkeys([
                    *plan["evidence_ids_used"], *(fact["evidence_id"] for fact in facts if fact.get("evidence_id")),
                ]))
            from app.agent_tools.workbench_knowledge import latest_note_plan_issues
            source_designs = [value["source_preparation"] for value in mapping_specs] or [plan["source_preparation"]]
            issues = []
            for design in source_designs:
                target = normalize_fqn(design.get("target_table") or "")
                explicit = [str(fact.get("quote") or "") for fact in facts
                            if fact.get("kind") in {"grain", "deduplication", "null_handling"}
                            and float(fact.get("confidence") or 0) >= 0.75
                            and (not fact.get("target_table") or normalize_fqn(fact["target_table"]) == target)]
                requirements = "\n".join([request, *explicit])
                if re.search(r"\blatest[- ]note\b", requirements, re.I):
                    issues.extend(latest_note_plan_issues(requirements, design))
            if issues:
                return ToolResult(status="needs_input", summary="The current plan omits requested note-handling behavior.",
                                  data={"required_repairs": list(dict.fromkeys(issues))},
                                  error_code="required_source_design_missing").model_dump(mode="json")
            source_designs = [value['source_preparation'] for value in mapping_specs] or [plan['source_preparation']]
            outside = [table for design in source_designs
                       for table in [design.get('driving_source'), *(design.get('supporting_sources') or []),
                                     *(base for derived in design.get('derived_sources') or [] for base in derived.get('base_source_tables') or [])]
                       if table and not self._within_current_source_scope(normalize_fqn(table))]
            if outside:
                return ToolResult(status='needs_input', summary='Current source bindings must stay within the requested source scope.',
                                  error_code='current_source_scope_mismatch').model_dump(mode='json')
            self._validated_supervisor_plan = plan
            self._pending_supervisor_plan = None
            self._prepared_plan_review = None
            self._persist_plan_state()
            return self._execute(
                "validate_migration_plan",
                lambda: ToolResult(
                    status="succeeded",
                    summary="The Deep supervisor plan passed host schema and table-scope validation.",
                    data=plan,
                    evidence_refs=plan["evidence_ids_used"],
                ),
                safe_input={
                    "source_count": len(referenced) - int(bool(source_spec.target_table)),
                    "has_target": bool(source_spec.target_table),
                    "decision_count": len(decisions or []),
                    "execution_step_count": len(execution_steps or []),
                },
            )

        def read_stored_semantic_context(
            source_tables: list[str] | None = None,
            target_table: str | None = None,
        ) -> dict[str, Any]:
            """Read stored semantic records for verified source and target tables."""
            context = self._context_provider()
            selected = [
                *[str(value) for value in (source_tables or []) if str(value).strip()],
                *([str(target_table)] if target_table else []),
            ]
            known_tables = {
                normalize_fqn(value)
                for value in [
                    *(context.get("authorized_source_scope") or []),
                    *(context.get("authorized_target_scope") or []),
                    *self._catalog_candidates,
                ]
                if len(identifier_parts(value)) == 3
            }
            unknown = sorted({
                value for value in selected
                if normalize_fqn(value) not in known_tables
            })
            if unknown:
                return ToolResult(
                    status="needs_input",
                    summary="Semantic context can only be read for verified table candidates.",
                    data={"unknown_tables": unknown},
                    error_code="unverified_semantic_selection",
                ).model_dump(mode="json")
            if self._workbench and hasattr(self._workbench, "read_stored_semantic_context"):
                return self._execute(
                    "read_stored_semantic_context",
                    lambda: self._workbench.read_stored_semantic_context(
                        context, source_tables or [], target_table
                    ),
                    safe_input={
                        "source_tables": source_tables or [],
                        "target_table": target_table,
                    },
                    cache_read=True,
                )
            page = dict(context.get("page_context") or {})
            semantic = dict(page.get("semantic_bundle") or page.get("semantic") or {})
            available = bool(
                semantic.get("bundle_hash")
                or semantic.get("composed_model_hash")
                or semantic.get("semantic_view_name")
                or semantic.get("view_name")
            )
            status = "available" if available else "unavailable"
            return self._execute(
                "read_stored_semantic_context",
                lambda: ToolResult(
                    status="succeeded",
                    summary=(
                        "Read the stored semantic context attached to this Workbench snapshot."
                        if available
                        else "Stored semantic context is unavailable; no semantic generation was attempted."
                    ),
                    data={
                        "status": status,
                        "source": "stored_registry",
                        "generation_allowed": False,
                        "semantic": semantic,
                    },
                    warnings=[] if available else ["semantic_context_unavailable"],
                    evidence_refs=[str(value) for value in [semantic.get("bundle_id"), semantic.get("bundle_hash")] if value],
                ),
                cache_read=True,
            )

        def workbench_rag(query: str, limit: int = 5) -> dict[str, Any]:
            """Search the existing governed Workbench RAG corpus with citations."""
            bounded_limit = max(1, min(limit, 10))
            return self._execute(
                "workbench_rag",
                lambda: self._workbench.search_workbench_rag(
                    self._context_provider(), query, bounded_limit
                ) if self._workbench else ToolResult(
                    status="failed",
                    summary="Workbench RAG search is unavailable.",
                    error_code="capability_unavailable",
                ),
                safe_input={"query": query[:4_000], "limit": bounded_limit},
                cache_read=True,
            )

        def search_run_attachments(query: str, limit: int = 8) -> dict[str, Any]:
            """Search only parsed files attached by the current user to this run."""
            bounded_limit = max(1, min(limit, 12))

            def search() -> ToolResult:
                if not self._workbench:
                    return ToolResult(status="failed", summary="Uploaded evidence search is unavailable.",
                                      error_code="capability_unavailable")
                passages = self._workbench.search_run_attachments(self._context_provider(), query, limit=bounded_limit)
                file_count = len({passage["attachment_id"] for passage in passages})
                summary = (f"Read {len(passages)} cited passage(s) from {file_count} uploaded file(s)."
                           if passages else "No uploaded passage matched this search.")
                return ToolResult(status="succeeded", summary=summary, data={"passages": passages})

            return self._execute(
                "search_run_attachments", search,
                safe_input={"query": query[:4_000], "limit": bounded_limit},
                cache_read=True,
            )

        def sql_analyst(
            question: str,
            source_tables: list[str] | None = None,
            target_table: str | None = None,
        ) -> dict[str, Any]:
            """Ask Cortex Analyst through a stored view or composed stored bundle."""
            context = self._context_provider()
            selected = [
                *[str(value) for value in (source_tables or []) if str(value).strip()],
                *([str(target_table)] if target_table else []),
            ]
            known_tables = {
                normalize_fqn(value)
                for value in [
                    *(context.get("authorized_source_scope") or []),
                    *(context.get("authorized_target_scope") or []),
                    *self._catalog_candidates,
                ]
                if len(identifier_parts(value)) == 3
            }
            unknown = sorted({
                value for value in selected
                if normalize_fqn(value) not in known_tables
            })
            if unknown:
                return ToolResult(
                    status="needs_input",
                    summary="Cortex Analyst can only use verified table candidates.",
                    data={"unknown_tables": unknown},
                    error_code="unverified_semantic_selection",
                ).model_dump(mode="json")
            prepared_source = dict((self._prepared_plan_candidate or {}).get("source_preparation") or {})
            prepared_tables = {normalize_fqn(value) for value in [
                prepared_source.get("driving_source"), *(prepared_source.get("supporting_sources") or [])
            ] if value}
            requested_tables = {normalize_fqn(value) for value in source_tables or []}
            prepared_relationships = (
                list(prepared_source.get("relationships") or [])
                if requested_tables and requested_tables == prepared_tables
                and str(prepared_source.get("target_table") or "").upper() == str(target_table or "").upper()
                else None
            )
            return self._execute(
                "sql_analyst",
                lambda: self._workbench.ask_sql_analyst(
                    context,
                    question,
                    source_tables=source_tables or [],
                    target_table=target_table,
                    relationships=prepared_relationships,
                    prefer_stored_model=True,
                ) if self._workbench else ToolResult(
                    status="failed",
                    summary="Cortex Analyst is unavailable.",
                    error_code="capability_unavailable",
                ),
                safe_input={
                    "question": question[:4_000],
                    "source_tables": source_tables or [],
                    "target_table": target_table,
                },
            )

        def convert_mapping_to_dbt(mapping_key: str = "") -> dict[str, Any]:
            """Convert a completed, validated run-owned mapping to canonical dbt artifacts."""
            return self._execute(
                "convert_mapping_to_dbt",
                lambda: self._workbench.convert_mapping_to_dbt(
                    self._context_provider(), mapping_key or None
                ) if self._workbench else ToolResult(
                    status="failed",
                    summary="dbt conversion is unavailable.",
                    error_code="capability_unavailable",
                ),
                safe_input={"mapping_key": mapping_key or None},
            )

        def generate_mapping_tests(mapping_key: str = "") -> dict[str, Any]:
            """Generate canonical test artifacts for a completed, validated mapping."""
            return self._execute(
                "generate_mapping_tests",
                lambda: self._workbench.generate_mapping_tests(
                    self._context_provider(), mapping_key or None
                ) if self._workbench else ToolResult(
                    status="failed",
                    summary="Mapping test generation is unavailable.",
                    error_code="capability_unavailable",
                ),
                safe_input={"mapping_key": mapping_key or None},
            )

        def run_mapping_contract_tests(mapping_key: str = "") -> dict[str, Any]:
            """Run host-owned contract assertions against a validated, unchanged mapping draft."""
            return self._execute("run_mapping_contract_tests",
                lambda: self._workbench.run_mapping_contract_tests(self._context_provider(), mapping_key or None)
                if self._workbench else ToolResult(status="failed", summary="Contract testing unavailable.", error_code="capability_unavailable"),
                safe_input={"mapping_key": mapping_key or None})

        def execute_migration_workflow(
            target_tables: list[str] | None = None,
            requested_mappings: list[str] | None = None,
            supervisor_plan: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            """Execute the guarded draft-only migration workflow after discovery and planning."""
            governed_plan = dict(self._validated_supervisor_plan or supervisor_plan or {})
            governed_plan["_discovered_catalog_tables"] = sorted(self._catalog_candidates)
            return self._execute(
                "execute_migration_workflow",
                lambda: ToolResult(
                    status="succeeded",
                    summary="The guarded migration executor returned control to the supervisor.",
                    data=self._workflow_executor(
                        target_tables or [], requested_mappings or [], governed_plan
                    ),
                ),
                safe_input={
                    "target_tables": target_tables or [],
                    "requested_mappings": requested_mappings or [],
                    "plan_summary": {
                        "has_source_preparation": bool(governed_plan.get("source_preparation")),
                        "has_auto_map": bool(governed_plan.get("auto_map")),
                    },
                },
            )

        def firm_values_inventory(target_tables: list[str]) -> dict[str, Any]:
            """Which firm values the planned target tables use, which this project holds, and who holds the rest."""
            return self._execute(
                "firm_values_inventory",
                lambda: self._workbench.firm_values_inventory(self._context_provider(), list(target_tables or []))
                if self._workbench else ToolResult(status="failed", summary="Firm values are unavailable.",
                                                   error_code="capability_unavailable"),
                safe_input={"target_tables": list(target_tables or [])},
            )

        def import_firm_values(
            source_project_id: str, names: list[str] | None = None, overwrite: bool = False,
            user_confirmed: bool = False,
        ) -> dict[str, Any]:
            """Copy firm values from another project into this one. Set user_confirmed only when the user said
            to import from that project (a planning answer or the request itself); values differ per firm."""
            def run() -> ToolResult:
                if not self._workbench:
                    return ToolResult(status="failed", summary="Firm values are unavailable.",
                                      error_code="capability_unavailable")
                if not self._allow_direct_mutation or not user_confirmed:
                    return ToolResult(
                        status="failed", error_code="confirmation_required",
                        summary=(f"Ask the user whether to import firm values from project {source_project_id} "
                                 "(one planning question listing the values), then call again with user_confirmed."),
                    )
                return self._workbench.import_firm_values(
                    self._context_provider(), source_project_id, names or None, overwrite=overwrite)
            return self._execute(
                "import_firm_values", run,
                safe_input={"source_project_id": source_project_id, "names": names or [], "overwrite": overwrite,
                            "user_confirmed": user_confirmed},
            )

        def remember_preference(statement: str, scope: str, subject: str | None = None) -> dict[str, Any]:
            """Save a durable preference or rule the user stated ("we never map soft-deleted rows", "always use
            the CRM owner for OWNER_ID"). scope: user (this user everywhere) or project (everyone in the project).
            Only for something the user asked to be remembered or stated as a standing rule, not a one-off answer."""
            return self._execute(
                "remember_preference",
                lambda: self._workbench.remember_user_preference(self._context_provider(), statement, scope, subject)
                if self._workbench else ToolResult(status="failed", summary="Preferences are unavailable.",
                                                   error_code="capability_unavailable"),
                safe_input={"scope": scope, "subject": subject, "statement": str(statement or "")[:300]},
            )

        self._plan_validator = validate_migration_plan
        self._prepare_evidence = prepare_migration_evidence
        functions = [
            resolve_source_scope, read_mapping_graph, read_mapping_definition, find_saved_target_mappings, create_project_setup, read_workbench_metadata_guide, inspect_workbench_context, search_catalog, search_catalog_batch, inspect_table_contract,
            inspect_table_contracts_batch, profile_table, execute_read_only_sql, retrieve_fir_evidence, verify_proposed_relationships,
            prepare_migration_evidence, prepare_multi_target_evidence, list_projects, search_precedents,
            list_project_templates, get_project_context, inspect_precedent_mapping, validate_migration_plan,
            read_stored_semantic_context, workbench_rag, search_run_attachments, sql_analyst,
            convert_mapping_to_dbt, generate_mapping_tests, run_mapping_contract_tests, firm_values_inventory,
            import_firm_values, remember_preference,
        ]
        if self._allow_direct_mutation:
            functions.append(execute_migration_workflow)
        return [StructuredTool.from_function(self._trace_early_refusals(function),
                    args_schema=PlanValidationArguments if function.__name__ == "validate_migration_plan" else None)
                for function in functions]

    def _trace_early_refusals(self, function: Callable[..., Any]) -> Callable[..., Any]:
        """Trace a tool refusal that returns before ``_execute`` records the call.

        Scope and input checks return early. Without an event the refusal is
        invisible in the chat and the run looks stalled while the model retries.
        """
        import functools

        @functools.wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            self._execute_depth.value = 0
            previous_submission=getattr(self._execute_depth,"model_plan_submission",False)
            self._execute_depth.model_plan_submission=function.__name__=="validate_migration_plan"
            try:
                result = function(*args, **kwargs)
            finally:
                self._execute_depth.model_plan_submission=previous_submission
            if function.__name__ == "validate_migration_plan" and isinstance(result, dict):
                with self._read_cache_lock:
                    if result.get("status") == "succeeded":
                        self._plan_validation_failure = None
                    elif result.get("status") in {"denied", "needs_input", "failed"}:
                        code = str(result.get("error_code") or "invalid_plan_contract")
                        prior = self._plan_validation_failure or {}
                        attempts = int(prior.get("attempts", 0)) + 1
                        self._plan_validation_failure = {
                            "error_code": code, "attempts": attempts,
                            "summary": result.get("summary"),
                            "validation_errors": (
                                dict(result.get("data") or {}).get("validation_errors")
                                or dict(result.get("data") or {}).get("required_repairs")
                                or []
                            ),
                        }
            self._save_discovery_state()
            if (not getattr(self._execute_depth, "value", 0) and isinstance(result, dict)
                    and result.get("status") in {"denied", "needs_input", "failed"}):
                name = function.__name__
                label = str(self.BUSINESS_METADATA.get(name, {}).get("business_label")
                            or name.replace("_", " ").capitalize())
                details = {key: value for key, value in dict(result.get("data") or {}).items()
                           if key in {"unknown_tables", "issues", "missing", "validation_errors"}}
                outside = dict(result.get('data') or {}).get('outside_current_scope')
                if isinstance(outside, list):
                    details['outside_current_scope'] = [normalize_fqn(value) for value in outside[:25]
                        if isinstance(value, str) and len(identifier_parts(value)) == 3]
                self._trace("tool.denied", "needs_review", f"{label}: {result.get('summary') or 'refused.'}", {
                    "trace_id": f"tool:{name}:refused:{uuid4().hex}", "kind": "tool", "label": label,
                    "error_code": result.get("error_code"),
                    "details": details,
                })
            return result

        return wrapper

    @property
    def plan_validation_failure(self) -> dict[str, Any] | None:
        return dict(self._plan_validation_failure) if self._plan_validation_failure else None

    @property
    def validated_supervisor_plan(self) -> dict[str, Any] | None:
        plan = self._validated_supervisor_plan
        if getattr(self, '_multi_target_active', False) and not (plan or {}).get('mapping_specs'):
            return None
        return dict(plan) if plan else None

    @staticmethod
    def _join_identity(value: dict[str, Any]) -> tuple[Any, ...]:
        return (
            normalize_fqn(value.get('left_table')), normalize_fqn(value.get('right_table')),
            str(value.get('join_type') or 'INNER').upper().removesuffix(' JOIN'),
            tuple(sorted((normalize_fqn(item.get('left_column')), normalize_fqn(item.get('right_column')),
                          str(item.get('operator') or '=').upper())
                         for item in value.get('conditions') or [] if isinstance(item, dict))),
            tuple(sorted((str(item.get('side') or 'left'), normalize_fqn(item.get('column')),
                          str(item.get('operator') or '='), str(item.get('value')))
                         for item in value.get('literal_filters') or [] if isinstance(item, dict))),
            normalize_fqn(value.get('normalized_lookup_alternative') or ''),
            normalize_fqn(value.get('left_relation_override')),
            normalize_fqn(value.get('right_relation_override')),
        )

    @classmethod
    def _merge_join_evidence(cls, *groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """One exact join contract can have several independent evidence receipts.

        Keep direction, type, composite conditions, filters and normalization in
        the identity. Provenance alone must not create another executable join.
        """
        merged = {}
        for group in groups:
            for item in group:
                if not isinstance(item,dict):
                    continue
                key = cls._join_identity(item)
                previous = merged.get(key)
                if previous is None:
                    merged[key] = dict(item)
                    continue
                value = {**previous, **item}
                for field in ('evidence_refs','evidence_ids','evidence_sources'):
                    entries = []
                    for raw in (previous.get(field), item.get(field)):
                        entries.extend([raw] if isinstance(raw,str) else
                            [v for v in raw if isinstance(v,str)] if isinstance(raw,list) else [])
                    if field == 'evidence_sources':
                        entries += [v for v in (previous.get('source'),item.get('source')) if isinstance(v,str) and v]
                    if entries:
                        value[field] = list(dict.fromkeys(entries))
                merged[key] = value
        return list(merged.values())

    def _mapping_spec_issues(
        self, mapping_specs: list[dict[str, Any]], dependencies: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Hold every mapping to the same evidence bar as a single-target plan.

        Each spec is compared with the evidence prepared for its own target, so
        one mapping's verified joins can never justify another mapping.
        """
        from app.agent_tools.source_readiness import disconnected_plan_sources

        issues: list[dict[str, Any]] = []

        def issue(spec: dict[str, Any], code: str, message: str, **details: Any) -> None:
            issues.append({"mapping_key": spec.get("mapping_key"), "target_table": spec.get("target_table"),
                           "error_code": code, "message": message, **details})

        keys = [str(spec.get("mapping_key") or "") for spec in mapping_specs]
        if len(set(keys)) != len(keys):
            issues.append({"error_code": "duplicate_mapping_key", "message": "Every mapping_spec needs a unique mapping_key."})
        targets = [str(spec.get("target_table") or "").strip('"').upper() for spec in mapping_specs]
        if len(set(targets)) != len(targets):
            issues.append({"error_code": "duplicate_target", "message": "Each target table may appear in only one mapping_spec."})
        for spec in mapping_specs:
            source = dict(spec.get("source_preparation") or {})
            driving = source.get("driving_source")
            supporting = list(source.get("supporting_sources") or [])
            prepared = self._prepared_plan_candidates.get(str(spec.get("target_table") or "").strip('"').upper())
            if prepared is None:
                issue(spec, "mapping_evidence_missing",
                      "Prepare evidence for this target (prepare_multi_target_evidence) before planning it.")
                continue
            if not driving:
                issue(spec, "driving_source_required", "Select one verified driving source.")
                continue
            if source.get("unresolved_items"):
                issue(spec, "source_design_incomplete", "Source design has unresolved evidence.",
                      unresolved=list(source.get("unresolved_items") or [])[:6])
                continue
            prepared_source = dict(prepared.get("source_preparation") or {})
            planned_tables = {normalize_fqn(value) for value in [driving, *supporting] if value}
            prepared_tables = {
                normalize_fqn(value)
                for value in [prepared_source.get("driving_source"), *(prepared_source.get("supporting_sources") or [])]
                if value
            }
            if prepared_tables and planned_tables != prepared_tables:
                issue(spec, "source_graph_evidence_stale",
                      "The selected sources differ from this target's prepared evidence.",
                      prepared_sources=sorted(prepared_tables), planned_sources=sorted(planned_tables))
                continue
            prepared_joins = {self._join_identity(item) for item in prepared_source.get("relationships") or []
                              if isinstance(item, dict)}
            if any(self._join_identity(item) not in prepared_joins
                   for item in source.get("relationships") or [] if isinstance(item, dict)):
                issue(spec, "unverified_plan_relationship",
                      "A join was not verified in this target's evidence package.")
                continue
            if supporting and not source.get("relationships") and not source.get("derived_sources") and not source.get("precedent_reference"):
                issue(spec, "join_definitions_required", "Every multi-source mapping needs verified joins.")
                continue
            if supporting and not source.get("precedent_reference"):
                disconnected = disconnected_plan_sources(driving, supporting, list(source.get("relationships") or []), list(source.get("derived_sources") or []))
                if disconnected:
                    issue(spec, "join_graph_incomplete", "Some sources have no verified join path.",
                          disconnected_sources=disconnected)
                    continue
            missing_sql = [
                str(item.get("name") or item.get("id") or "derived source")
                for item in source.get("derived_sources") or []
                if isinstance(item, dict) and not str(item.get("sql") or item.get("sql_outline") or "").strip()
            ]
            if missing_sql:
                issue(spec, "derived_source_sql_required", "Derived sources need executable SQL.", missing_sql=missing_sql)
        known_keys = set(keys)
        consumers: dict[str, set[str]] = {}
        for edge in dependencies:
            consumer, producer = str(edge.get("consumer_mapping") or ""), str(edge.get("producer_mapping") or "")
            if consumer not in known_keys or producer not in known_keys:
                issues.append({"error_code": "unknown_dependency_mapping",
                               "message": f"Dependency {producer} -> {consumer} names a mapping that is not planned."})
            elif edge.get("required", True) and not edge.get("producer_columns"):
                # An edge without producer columns can never be satisfied and
                # would leave the consumer waiting until review.
                issues.append({"error_code": "dependency_producer_columns_required",
                               "message": f"Dependency {producer} -> {consumer} must name producer_columns."})
            consumers.setdefault(consumer, set()).add(producer)
        from app.migration_workflow.dependency_inference import find_cycle
        cycle = find_cycle(consumers)
        if cycle:
            issues.append({"error_code": "dependency_cycle",
                           "message": "Mapping dependencies form a cycle: " + ", ".join(sorted(cycle))})
        return issues

    @property
    def prepared_plan_candidate(self) -> dict[str, Any] | None:
        candidate = self._multi_target_plan_candidate if getattr(self, '_multi_target_active', False) else self._prepared_plan_candidate
        return deepcopy(candidate) if candidate else None

    @property
    def prepared_plan_review(self) -> dict[str, Any] | None:
        outcome = getattr(self, '_multi_target_outcome', {})
        if outcome and not getattr(self, '_multi_target_plan_candidate', None):
            return {'target_table': '', 'multi_target_outcome': deepcopy(outcome),
                    'unresolved': [str(item['target_table']) + ': ' + str(item.get('error_code') or item['status'])
                                   for item in outcome.get('targets') or [] if item.get('status') != 'ready']}
        return dict(self._prepared_plan_review) if self._prepared_plan_review else None

    @property
    def evidence_failure(self) -> dict[str, Any] | None:
        return dict(self._evidence_failure) if self._evidence_failure else None

    def validate_prepared_plan(self) -> dict[str, Any]:
        """Host fallback for a model that stalls after evidence preparation."""
        candidate = self.prepared_plan_candidate
        # Keep supervisor repairs (coverage, SQL steps, explicit project choice),
        # but never expose a per-target plan before the aggregate is available.
        if candidate is not None:
            candidate = self._validated_supervisor_plan or candidate
        return self._validate_prepared_candidate(candidate)

    def _validate_prepared_candidate(self, candidate: dict[str, Any] | None) -> dict[str, Any]:
        """Validate the exact host candidate, including a target still being settled."""
        if self._plan_validator is None or candidate is None:
            return ToolResult(
                status="needs_input",
                summary="No prepared migration plan candidate is available.",
                error_code="prepared_plan_unavailable",
            ).model_dump(mode="json")
        return self._plan_validator(dict(candidate))

    def restore_prepared_plan_for_checkpoint(
        self, candidate: dict[str, Any], catalog_candidates: list[str],
    ) -> bool:
        """Restore only the server-stored, scoped plan while resuming a question."""
        from app.agent_tools.join_research import table_name

        source = dict(candidate.get("source_preparation") or {})
        selected = {table_name(value) for value in [
            source.get("driving_source"), *(source.get("supporting_sources") or []),
        ] if value}
        visible = {table_name(value) for value in catalog_candidates}
        context = self._context_provider()
        if not selected or not selected <= visible or not all(
            self._within_authorized_table_scope(table, context) for table in visible
        ):
            return False
        with self._catalog_lock:
            self._catalog_candidates.update(visible)
        self._prepared_plan_candidate = deepcopy(candidate)
        self._validated_supervisor_plan = None
        return True

    def _candidate_for_join_repair(self) -> dict[str, Any]:
        """Keep a model's proposed choices while repairing the same source graph."""
        current=deepcopy(self._prepared_plan_candidate or {})
        pending=getattr(self,"_pending_supervisor_plan",None)
        if not isinstance(pending,dict):return current
        def identity(plan):
            source=dict(plan.get("source_preparation") or {})
            return (normalize_fqn(source.get("target_table")),normalize_fqn(source.get("driving_source")),
                    frozenset(normalize_fqn(table) for table in source.get("supporting_sources") or []))
        return deepcopy(pending) if identity(current)==identity(pending) else current

    def apply_reviewed_join_path(self, joins: list[dict[str, Any]],
                                 excluded: list[str] | None = None) -> dict[str, Any]:
        """Stage explicitly reviewed joins (and user-excluded sources) after checking current contracts."""
        from app.agent_tools.join_research import normalized_candidate, table_name
        from app.agent_tools.source_readiness import disconnected_plan_sources

        candidate = self._candidate_for_join_repair()
        repairing_pending = candidate == getattr(self, "_pending_supervisor_plan", None)
        source = dict(candidate.get("source_preparation") or {})
        removed = {table_name(value) for value in excluded or []} - {table_name(source.get("driving_source"))}
        removed.discard("")
        if removed:
            source = self._without_sources(source, removed)
        selected = {table_name(value) for value in [source.get("driving_source"), *(source.get("supporting_sources") or [])]}
        selected.discard("")
        visible = {table_name(value) for value in self._catalog_candidates}
        if not selected or self._workbench is None:
            return ToolResult(status="needs_input", summary="The current source selection is unavailable.",
                              error_code="source_selection_unavailable").model_dump(mode="json")
        verified = []
        contracts: dict[str, dict[str, Any]] = {}
        for raw in joins:
            item = normalized_candidate(raw)
            if not item or not {item["left_table"], item["right_table"]} <= visible | selected:
                return ToolResult(status="needs_input", summary="A proposed join is outside the selected source graph.",
                                  error_code="join_scope_invalid").model_dump(mode="json")
            for side in ("left", "right"):
                table = item[f"{side}_table"]
                inspected = self._workbench.inspect_table_contract(table)
                if inspected.status != "succeeded":
                    return inspected.model_dump(mode="json")
                columns = {str(value).upper() for value in inspected.data.get("columns") or []}
                contracts[table] = {str(value.get("name") or "").upper(): str(value.get("type") or "").upper()
                                    for value in inspected.data.get("column_contracts") or [] if isinstance(value, dict)}
                if any(condition[f"{side}_column"].upper() not in columns for condition in item["conditions"]):
                    return ToolResult(status="needs_input", summary=f"A proposed join column is absent from {table}.",
                                      error_code="join_column_invalid").model_dump(mode="json")
                if side == "right" and item.get("normalized_lookup_alternative") not in (None, *columns):
                    return ToolResult(status="needs_input", summary=f"The lookup alias column is absent from {table}.",
                                      error_code="join_column_invalid").model_dump(mode="json")
                if any(entry["column"] not in columns for entry in item.get("literal_filters") or [] if entry["side"] == side):
                    return ToolResult(status="needs_input", summary=f"A proposed join filter column is absent from {table}.",
                                      error_code="join_column_invalid").model_dump(mode="json")
            for condition in item["conditions"]:
                left_type = contracts[item["left_table"]].get(condition["left_column"])
                right_type = contracts[item["right_table"]].get(condition["right_column"])
                if left_type and right_type and (
                    self._workbench._type_family(left_type) != self._workbench._type_family(right_type)
                ):
                    return ToolResult(status="needs_input", summary="The proposed join columns have different current types.",
                                      error_code="join_type_mismatch").model_dump(mode="json")
            if item.get("normalized_lookup_alternative"):
                left_type = contracts[item["left_table"]].get(item["conditions"][0]["left_column"])
                alias_type = contracts[item["right_table"]].get(item["normalized_lookup_alternative"])
                if left_type and alias_type and (self._workbench._type_family(left_type) != "text" or
                                                 self._workbench._type_family(alias_type) != "text"):
                    return ToolResult(status="needs_input", summary="Normalized lookup columns must be text.",
                                      error_code="join_type_mismatch").model_dump(mode="json")
            verified.append(item)
        bridge_tables = {item[f"{side}_table"] for item in verified for side in ("left", "right")} - selected
        if bridge_tables:
            source["supporting_sources"] = list(dict.fromkeys([
                *list(source.get("supporting_sources") or []), *sorted(bridge_tables)]))
            rationale = dict(source.get("source_rationale") or {})
            for table in bridge_tables:
                rationale[table] = "User-reviewed bridge in the current source graph."
            source["source_rationale"] = rationale
        selected_columns = {table_name(table): list(columns) for table, columns in
                            dict(source.get("selected_columns_by_table") or {}).items()}
        for item in verified:
            for side in ("left", "right"):
                table = item[f"{side}_table"]
                selected_columns[table] = list(dict.fromkeys([
                    *selected_columns.get(table, []),
                    *(condition[f"{side}_column"] for condition in item["conditions"]),
                    *([item["normalized_lookup_alternative"]] if side == "right" and item.get("normalized_lookup_alternative") else []),
                    *(entry["column"] for entry in item.get("literal_filters") or [] if entry["side"] == side),
                ]))
        source["selected_columns_by_table"] = selected_columns
        # The resulting graph includes a user-reviewed decision and is no
        # longer an exact reuse of the historical source snapshot.
        source["precedent_reference"] = {}
        source["relationships"] = list({json.dumps(item, sort_keys=True): item
                                        for item in [*list(source.get("relationships") or []), *verified]}.values())
        missing = disconnected_plan_sources(source.get("driving_source"),
                                            list(source.get("supporting_sources") or []), source["relationships"], list(source.get("derived_sources") or []))
        if missing:
            return ToolResult(status="needs_input", summary="The reviewed joins still leave sources disconnected.",
                              data={"disconnected_sources": missing}, error_code="join_graph_incomplete").model_dump(mode="json")
        source["unresolved_items"] = [value for value in source.get("unresolved_items") or []
                                      if not str(value).startswith("Current relationship evidence has no join path")]
        candidate["source_preparation"] = source
        # With every join now resolved, columns still lacking an in-scope
        # candidate are shown in the plan as explicit, reviewable gaps rather
        # than blocking approval (validation still refuses a plan covering none).
        candidate["auto_map"] = {**dict(candidate.get("auto_map") or {}), "allow_partial_coverage": True}
        self._prepared_plan_candidate = candidate
        candidate_key = str(source.get("target_table") or "").strip('"').upper()
        if candidate_key in self._prepared_plan_candidates:
            self._prepared_plan_candidates[candidate_key] = deepcopy(candidate)
        if repairing_pending:
            self._pending_supervisor_plan = deepcopy(candidate)
        self._validated_supervisor_plan = None
        # A later value/CTE validation failure must not resurrect the old join
        # findings or discard these checked receipts on checkpoint restore.
        self._refresh_verified_join_review(candidate)
        self._persist_plan_state()
        return self._validate_prepared_candidate(candidate)

    @staticmethod
    def _without_sources(source: dict[str, Any], removed: set[str]) -> dict[str, Any]:
        """``source_preparation`` with user-excluded supporting tables and everything built on them removed."""
        from app.agent_tools.join_research import table_name

        def uses_removed(item: Any) -> bool:
            return isinstance(item, dict) and bool(
                {table_name(item.get("left_table")), table_name(item.get("right_table"))} & removed)

        source = dict(source)
        source["supporting_sources"] = [value for value in source.get("supporting_sources") or []
                                        if table_name(value) not in removed]
        for key in ("source_rationale", "selected_columns_by_table", "filters"):
            if isinstance(source.get(key), dict):
                source[key] = {name: value for name, value in source[key].items() if table_name(name) not in removed}
        source["relationships"] = [item for item in source.get("relationships") or [] if not uses_removed(item)]
        # A CTE over an excluded table cannot be built; its columns become gaps.
        source["derived_sources"] = [
            item for item in source.get("derived_sources") or []
            if not (isinstance(item, dict) and {table_name(value) for value in item.get("base_source_tables") or []} & removed)
        ]
        source["unresolved_items"] = [value for value in source.get("unresolved_items") or []
                                      if not any(str(value).upper().endswith(table) for table in removed)]
        source["excluded_sources"] = sorted({*(source.get("excluded_sources") or []), *removed})
        # The graph no longer matches the historical snapshot exactly.
        source["precedent_reference"] = {}
        return source

    @classmethod
    def public_contracts(cls) -> list[dict[str, Any]]:
        contracts: list[dict[str, Any]] = []
        for contract in cls.CONTRACTS:
            data = contract.model_dump(mode="json")
            data.update(cls.BUSINESS_METADATA.get(contract.name, {}))
            data["business_label"] = data.get("business_label") or contract.name.replace("_", " ").title()
            data["purpose"] = data.get("purpose") or contract.description
            data["when_to_use"] = data.get("when_to_use") or "When the active migration plan requires this capability."
            data["when_not_to_use"] = data.get("when_not_to_use") or "For conversational or diagnostic turns that do not require migration execution."
            data["expected_output"] = data.get("expected_output") or "A structured, traceable capability result"
            contracts.append(data)
        return contracts

    @classmethod
    def capability_answer(cls) -> str:
        """The "what can you do" answer, generated from the registered capabilities.

        Grouped by what a capability may change (its declared risk), so the
        answer stays accurate when tools are added or removed. Only
        capabilities with business metadata are user-facing.
        """
        groups = (
            ({ToolRisk.READ}, "Research and answer (read-only)"),
            ({ToolRisk.DRAFT_WRITE}, "Create and validate run-owned drafts"),
            ({ToolRisk.APPROVAL_REQUIRED, ToolRisk.PUBLISH}, "Publish (only after your explicit approval)"),
        )
        sections = []
        for risks, heading in groups:
            lines = [f"- **{meta['business_label']}**: {meta['purpose']}"
                     for contract in cls.CONTRACTS
                     if contract.risk in risks and (meta := cls.BUSINESS_METADATA.get(contract.name))
                     and meta.get("business_label") and meta.get("purpose")]
            if lines:
                sections.append(f"**{heading}**\n" + "\n".join(lines))
        return (
            "I'm the AIA Migration Workbench agent. These are the capabilities I can use:\n\n"
            + "\n\n".join(sections)
            + "\n\nI pause only for low-confidence decisions, publication, or changes to your own work. "
              "Name a target table and its source schema to start a mapping, or turn on **Plan** to review "
              "the plan before anything is drafted."
        )
