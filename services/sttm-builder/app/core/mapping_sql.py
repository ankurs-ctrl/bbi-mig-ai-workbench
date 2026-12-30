from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

from snowflake.snowpark import Session
from sqlglot import exp, parse, parse_one
from sqlglot.errors import ParseError, SqlglotError, TokenError

from app.core.exceptions import SnowflakeAgentError
from app.core.join_connector import join_connector
from app.core.config import Settings
from app.core.mapping_contracts import valid_attribute_expression
from app.core.snowflake_analyst import SnowflakeAnalystClient
from app.core.performance import measured, observe
from app.schema.mapping_sql import (
    MappingSqlCompileRequest,
    MappingSqlCompileResponse,
    MappingSqlGraphRepairRequest,
    MappingSqlGraphRepairResponse,
    MappingSqlGraphRepairChange,
    MappingSqlGraphRepairCteChange,
    MappingSqlMappingItem,
    MappingSqlPreviewColumn,
    MappingSqlPreviewRequest,
    MappingSqlPreviewResponse,
    MappingSqlPreviewRow,
    MappingSqlReviewRequest,
    MappingSqlReviewResponse,
    MappingSqlParseRequest,
    MappingSqlParseResponse,
)
from app.schema.sttm_builder import (
    RelationEdge,
    RelationGraphContext,
    RelationNode,
    RelationNodeKind,
    RelationshipConditionItem,
    ValueBinding,
    RelationshipLiteralFilter,
)
from app.core.sql_parser import active_sql_lineage, parse_sql_document
from app.core.lookup_sql import normalized_lookup_relation
from app.core.sql_execution_guard import is_single_read_only_query
from app.core.cortex_completion import CortexCompletionUnavailable, complete_text

logger = logging.getLogger(__name__)


def suggested_column(name: str, available) -> str | None:
    """One clear existing column for a mistyped name; ambiguous or distant names get no suggestion."""
    def key(value):
        return re.sub(r"[^A-Z0-9]", "", str(value).upper())
    wanted = key(name)
    if len(wanted) < 4:
        return None
    same = [column for column in available if key(column) == wanted]
    if len(same) == 1:
        return same[0]
    contained = [column for column in available if len(key(column)) >= 4
                 and (key(column) in wanted or wanted in key(column))]
    return contained[0] if len(contained) == 1 else None


class UnknownRelationColumnError(ValueError):
    """A mapping reads a column its relation does not produce."""

    def __init__(self, column: str, relation_id: str, available):
        self.column, self.relation_id = column, relation_id
        self.available = sorted(available)
        self.suggestion = suggested_column(column, self.available)
        hint = f"Did you mean {self.suggestion}? " if self.suggestion else ""
        super().__init__(f"Column {column} is not produced by relation {relation_id}. {hint}"
                         f"Available columns: {', '.join(self.available)}")

# Snowflake reserved keywords; a readable relation name must not be one of them.
_SQL_RESERVED_WORDS = frozenset("""
ACCOUNT ALL ALTER AND ANY AS BETWEEN BY CASE CAST CHECK COLUMN CONNECT CONNECTION CONSTRAINT CREATE CROSS
CURRENT CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER DATABASE DELETE DISTINCT DROP ELSE EXCEPT
EXISTS FALSE FOLLOWING FOR FROM FULL GRANT GROUP GSCLUSTER HAVING ILIKE IN INCREMENT INNER INSERT INTERSECT
INTO IS ISSUE JOIN LATERAL LEFT LIKE LIMIT LOCALTIME LOCALTIMESTAMP MINUS NATURAL NOT NULL OF OFFSET ON OR
ORDER ORGANIZATION OVER PARTITION QUALIFY REGEXP REVOKE RIGHT RLIKE ROW ROWS SAMPLE SCHEMA SELECT SET SOME
START TABLE TABLESAMPLE THEN TO TOP TRIGGER TRUE TRY_CAST UNION UNIQUE UPDATE USING VALUES VIEW WHEN
WHENEVER WHERE WINDOW WITH
""".split())


# An unqualified ``source`` word: not a qualifier (``source.X``), not part of a
# longer identifier, a $placeholder or a quoted name.
_SOURCE_PLACEHOLDER_RE = re.compile(r'(?<![\w$."])source(?![\w"]|\s*\.)', re.IGNORECASE)


def _identity_digest(identity: str) -> str:
    """The relation-alias digest the frontend appends (relation-alias.ts identityDigest).

    FNV-1a over UTF-16 code units, rendered base-36, last six characters.
    """
    value = 0x811C9DC5
    data = identity.encode("utf-16-le")
    for index in range(0, len(data), 2):
        value ^= data[index] | (data[index + 1] << 8)
        value = (value * 0x01000193) & 0xFFFFFFFF
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    text = ""
    while True:
        value, remainder = divmod(value, 36)
        text = digits[remainder] + text
        if not value:
            break
    return text.rjust(6, "0")[-6:]


_PLACEHOLDER_MESSAGES = (
    "-- No columns mapped yet. Map columns to generate SQL.",
    "-- Select source tables and relationships in Step 1 to generate SQL.",
)

# Snowflake reserved keywords (plus a few clause words): never used as a relation alias.
_SQL_RESERVED_WORDS = frozenset("""
ACCOUNT ALL ALTER AND ANY AS BETWEEN BY CASE CAST CHECK COLUMN CONNECT CONNECTION CONSTRAINT CREATE CROSS
CURRENT CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER DATABASE DELETE DISTINCT DROP ELSE EXCEPT
EXISTS FALSE FOLLOWING FOR FROM FULL GRANT GROUP GSCLUSTER HAVING ILIKE IN INCREMENT INNER INSERT INTERSECT
INTO IS ISSUE JOIN LATERAL LEFT LIKE LIMIT LOCALTIME LOCALTIMESTAMP MINUS NATURAL NOT NULL OF OFFSET ON OR
ORDER ORGANIZATION OVER PARTITION QUALIFY REGEXP REVOKE RIGHT RLIKE ROW ROWS SAMPLE SCHEMA SELECT SET SOME
START TABLE TABLESAMPLE THEN TO TOP TRIGGER TRUE TRY_CAST UNION UNIQUE UPDATE USING VALUES VIEW WHEN
WHENEVER WHERE WINDOW WITH
""".split())


@dataclass
class _QueryExecutionResult:
    columns: list[MappingSqlPreviewColumn]
    rows: list[MappingSqlPreviewRow]


class MappingSqlService:
    def __init__(
        self,
        *,
        session: Session,
        analyst_client: SnowflakeAnalystClient,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._analyst = analyst_client
        self._settings = settings

    def repair_graph(self, body: MappingSqlGraphRepairRequest) -> MappingSqlGraphRepairResponse:
        """Propose row-level repairs against the current graph; accept only compiled SQL."""
        request = body.compile_request
        try:
            self.compile(request.model_copy(update={"validate_with_explain": True}))
        except Exception as exc:
            compiler_error = str(exc)
        else:
            return MappingSqlGraphRepairResponse(repaired=False, summary="The current mapping already compiles.")

        graph = request.relation_graph
        graph_contract = [
            {
                "relation_id": node.relation_id,
                "alias": node.alias,
                "columns": sorted(self._relation_output_columns(node)),
                "sql_text": node.sql_text if node.kind in {RelationNodeKind.DERIVED_SOURCE, RelationNodeKind.CTE} else None,
            }
            for node in graph.nodes
        ]
        mappings = [
            {
                "target_column": mapping.target_column,
                "expression": mapping.expression,
                "source_dependencies": mapping.source_dependencies or mapping.source_columns,
                "rule": mapping.nl_rule or mapping.rule,
            }
            for mapping in request.mappings
        ]
        prompt = (
            "Repair only mapping expressions, source dependencies, or saved derived SQL/CTEs that cause this Snowflake SQL compiler error. "
            "Use only columns and aliases in the current relation graph. Preserve the business rule, joins, "
            "target aliases, and all unaffected rows. Do not invent a relation or column. "
            "For a CTE repair, keep its output columns and business meaning. Never alter a join relationship or physical table. "
            "If the error cannot be repaired from verified columns, return empty arrays. "
            "Return JSON only: {\"changes\":[{\"target_column\":\"...\",\"expression\":\"scalar SQL\","
            "\"source_dependencies\":[\"alias.COLUMN\"],\"reason\":\"...\"}],"
            "\"cte_changes\":[{\"relation_id\":\"...\",\"sql\":\"SELECT ...\",\"reason\":\"...\"}]}.\n"
            f"Compiler error: {compiler_error}\n"
            f"Current graph: {json.dumps(graph_contract)}\n"
            f"Mappings: {json.dumps(mappings)}"
        )
        model = self._settings.fir_upload_explanation_model if self._settings else "claude-haiku-4-5"
        try:
            parsed = self._parse_json_object(complete_text(self._session, model=model, prompt=prompt))
        except Exception as exc:
            logger.warning("Mapping graph repair unavailable: %s", exc)
            return MappingSqlGraphRepairResponse(repaired=False, summary=f"No validated repair was available: {compiler_error}")
        proposed = parsed.get("changes")
        proposed_ctes = parsed.get("cte_changes")
        if not isinstance(proposed, list):
            proposed = []
        if not isinstance(proposed_ctes, list):
            proposed_ctes = []
        if not proposed and not proposed_ctes:
            return MappingSqlGraphRepairResponse(repaired=False, summary=f"The mapping agent could not safely repair this graph: {compiler_error}")

        by_target = {mapping.target_column.upper(): mapping for mapping in request.mappings}
        changes: list[MappingSqlGraphRepairChange] = []
        cte_changes: list[MappingSqlGraphRepairCteChange] = []
        updated = {mapping.target_column.upper(): mapping for mapping in request.mappings}
        for raw in proposed:
            if not isinstance(raw, dict):
                continue
            target = str(raw.get("target_column") or "").strip().upper()
            expression = str(raw.get("expression") or "").strip()
            dependencies = raw.get("source_dependencies")
            original = by_target.get(target)
            if not original or not expression or not isinstance(dependencies, list):
                continue
            if original.mapping_mode != "source":
                continue
            dependency_list = [str(item).strip() for item in dependencies if str(item).strip()]
            if not dependency_list:
                continue
            updated[target] = original.model_copy(update={
                "expression": expression,
                "source_column": ", ".join(dependency_list),
                "source_columns": dependency_list,
                "source_dependencies": dependency_list,
            })
            changes.append(MappingSqlGraphRepairChange(
                target_column=original.target_column,
                previous_expression=original.expression,
                proposed_expression=expression,
                source_dependencies=dependency_list,
                reason=str(raw.get("reason") or "Aligned with the current relation graph."),
            ))
        updated_nodes = {node.relation_id: node for node in graph.nodes}
        for raw in proposed_ctes:
            if not isinstance(raw, dict):
                continue
            relation_id = str(raw.get("relation_id") or "").strip()
            proposed_sql = str(raw.get("sql") or "").strip().rstrip(";")
            original_node = updated_nodes.get(relation_id)
            if not original_node or original_node.kind not in {RelationNodeKind.DERIVED_SOURCE, RelationNodeKind.CTE}:
                continue
            if not original_node.sql_text or not proposed_sql or proposed_sql == original_node.sql_text:
                continue
            try:
                self._assert_read_only_query(proposed_sql)
                from app.core.sql_execution_guard import validate_relations
                allowed = {
                    node.table.qualified_name
                    for node in graph.nodes if node.table is not None
                }
                allowed.update(
                    node.physical_view_name
                    for node in graph.nodes if node.physical_view_name
                )
                validate_relations(
                    proposed_sql,
                    allowed,
                    allowed_functions=set(getattr(self._settings, "migration_agent_sql_allowed_functions", []) or []),
                )
            except (ValueError, PermissionError):
                continue
            proposed_node = original_node.model_copy(update={"sql_text": proposed_sql})
            required_outputs = self._relation_output_columns(original_node)
            parsed_outputs = self._relation_output_columns(proposed_node.model_copy(update={"output_columns": []}))
            if required_outputs and not required_outputs.issubset(parsed_outputs):
                continue
            updated_nodes[relation_id] = proposed_node
            cte_changes.append(MappingSqlGraphRepairCteChange(
                relation_id=relation_id,
                previous_sql=original_node.sql_text,
                proposed_sql=proposed_sql,
                reason=str(raw.get("reason") or "Corrected the saved derived SQL while preserving its output contract."),
            ))
        if not changes and not cte_changes:
            return MappingSqlGraphRepairResponse(repaired=False, summary="The agent returned no valid mapping changes.")
        candidate = request.model_copy(update={
            "mappings": [updated[mapping.target_column.upper()] for mapping in request.mappings],
            "relation_graph": graph.model_copy(update={"nodes": [updated_nodes[node.relation_id] for node in graph.nodes]}),
            "validate_with_explain": True,
        })
        try:
            compiled = self.compile(candidate)
        except Exception as exc:
            return MappingSqlGraphRepairResponse(repaired=False, summary=f"The proposed changes did not compile: {exc}")
        if not compiled.ready:
            return MappingSqlGraphRepairResponse(repaired=False, summary="The proposed SQL still has unresolved value bindings.")
        return MappingSqlGraphRepairResponse(
            repaired=True,
            summary="The proposed mapping changes passed Snowflake compilation. Review them before applying.",
            changes=changes,
            cte_changes=cte_changes,
            compiled=compiled,
        )

    @measured("mapping_sql.review.total")
    def review(self, body: MappingSqlReviewRequest) -> MappingSqlReviewResponse:
        preview_sql = self._normalize_sql(body.preview_sql)
        generated_sql = self._normalize_sql(body.generated_sql)
        if not preview_sql:
            raise ValueError("Preview SQL is empty.")
        if self._is_placeholder_sql(preview_sql) or self._is_placeholder_sql(generated_sql):
            raise ValueError("Map at least one target attribute before validating SQL.")
        undefined_values = self._undefined_value_review(body, preview_sql, generated_sql)
        if undefined_values is not None:
            return undefined_values

        warnings: list[str] = []
        syntax_valid = False
        execution_ready = False
        validation_error: str | None = None
        validation_started = time.perf_counter()
        try:
            syntax_valid = self._validate_preview_sql(preview_sql)
            execution_ready = syntax_valid
        except Exception as exc:
            validation_error = self._summarize_sql_error(exc)
            warnings.append(
                "The original SQL did not pass Snowflake validation. A suggested repair will be attempted if an analyst review is available."
            )
        finally:
            observe(
                "mapping_sql.review.snowflake_validation",
                (time.perf_counter() - validation_started) * 1000,
            )

        optimized_preview_sql: str | None = None
        optimized_generated_sql: str | None = None
        optimized_script_sql: str | None = None
        review_summary = (
            "The generated SQL is ready to preview."
            if not validation_error
            else "The generated SQL needs a fix before it can be previewed."
        )
        review_agent = "CORTEX_ANALYST"
        optimized = False
        review_kind: Literal["none", "optimization", "repair"] = "none"

        analyst_completed = False
        should_ask_analyst = bool(
            (body.semantic_view_name or body.semantic_model_yaml)
            and (validation_error or body.attempt_ai_repair or body.request_optimization)
        )
        if should_ask_analyst:
            try:
                analyst_started = time.perf_counter()
                analyst_response = self._analyst.ask(
                    question=self._build_review_prompt(body, body.canonical_preview_sql or preview_sql, validation_error=validation_error),
                    semantic_view=body.semantic_view_name,
                    semantic_model_yaml=body.semantic_model_yaml,
                )
                analyst_completed = True
                if analyst_response.text and not self._is_unhelpful_review_summary(analyst_response.text):
                    review_summary = analyst_response.text.strip()
                candidate_sql = self._normalize_sql(analyst_response.sql)
                candidate_canonical_sql = candidate_sql
                candidate_sql = self.resolve_sql_placeholders(candidate_sql, body.relation_graph)
                if candidate_sql and candidate_sql != preview_sql:
                    if body.canonical_preview_sql and {
                        name.upper() for name in self._placeholders_in_sql(body.canonical_preview_sql)
                    } - {name.upper() for name in self._placeholders_in_sql(candidate_canonical_sql or "")}:
                        warnings.append("The suggested optimization removed project firm-value bindings; the original SQL was kept.")
                    elif not self._covers_target_aliases(candidate_sql, body.mappings):
                        warnings.append(
                            "Cortex Analyst suggested SQL that did not preserve every target alias, so the original SQL was kept."
                        )
                    elif self._candidate_sql_is_valid(candidate_sql):
                        optimized_preview_sql = candidate_sql
                        if body.relation_graph and candidate_canonical_sql:
                            optimized_script_sql = self._firm_value_script(candidate_canonical_sql, body.relation_graph,
                                self._resolved_placeholder_sql(body.relation_graph))
                        optimized_generated_sql = self._rebuild_insert_sql(
                            generated_sql,
                            candidate_sql,
                        )
                        optimized = self._normalize_sql(candidate_sql) != preview_sql or not syntax_valid
                        review_kind = "repair" if validation_error else "optimization"
                        syntax_valid = True
                        execution_ready = True
                        if validation_error:
                            review_summary = (
                                "The original SQL had a validation issue. Cortex Analyst suggested a repaired SQL version for your approval."
                            )
                        elif not analyst_response.text or self._is_unhelpful_review_summary(analyst_response.text):
                            review_summary = (
                                "Cortex Analyst found an optimized SQL version. Review the suggested changes before previewing results."
                            )
                    else:
                        warnings.append(
                            "Cortex Analyst suggested an alternative SQL shape, but it did not pass validation, so the original SQL was kept."
                        )
                observe(
                    "mapping_sql.review.analyst",
                    (time.perf_counter() - analyst_started) * 1000,
                    cache_source=analyst_response.response_metadata.get("cache_source", "unknown"),
                )
            except SnowflakeAgentError as exc:
                review_agent = "SNOWFLAKE_EXECUTOR"
                warnings.append(f"Cortex Analyst review was skipped: {exc}")
            except Exception as exc:  # pragma: no cover - defensive
                review_agent = "SNOWFLAKE_EXECUTOR"
                warnings.append(f"Cortex Analyst review failed: {exc}")
        elif not (body.semantic_view_name or body.semantic_model_yaml):
            review_agent = "SNOWFLAKE_EXECUTOR"
            warnings.append(
                "No semantic view was available, so SQL review used Snowflake execution checks only."
            )
        else:
            review_agent = "SNOWFLAKE_EXECUTOR"

        if body.request_optimization and execution_ready and not optimized_preview_sql:
            from sqlglot.optimizer.eliminate_ctes import eliminate_ctes

            canonical = body.canonical_preview_sql or preview_sql
            try:
                original = parse_one(canonical, read="snowflake")
                candidate = eliminate_ctes(original.copy())
                if candidate != original:
                    candidate_canonical = candidate.sql(dialect="snowflake")
                    candidate_sql = self.resolve_sql_placeholders(candidate_canonical, body.relation_graph)
                    if self._candidate_sql_is_valid(candidate_sql):
                        optimized_preview_sql = candidate_sql
                        optimized_generated_sql = self._rebuild_insert_sql(generated_sql, candidate_sql)
                        if body.relation_graph:
                            optimized_script_sql = self._firm_value_script(candidate_canonical, body.relation_graph,
                                self._resolved_placeholder_sql(body.relation_graph))
                        optimized = True
                        review_kind = "optimization"
                        review_agent = "SNOWFLAKE_EXECUTOR"
                        review_summary = "Removed unused CTEs. The optimized SQL passed Snowflake validation."
            except Exception:
                # Optional optimization must preserve the working SQL on failure.
                warnings.append("Unused CTEs could not be checked automatically.")
            if not optimized_preview_sql:
                review_summary = (
                    "Cortex Analyst found no optimization that passed validation."
                    if analyst_completed
                    else "No validated optimization was found. Cortex Analyst was unavailable for this review."
                ) + " The original SQL is ready to preview."

        if validation_error and not optimized_preview_sql:
            repaired_preview_sql, repair_summary = self._attempt_sql_repair(
                body.canonical_preview_sql or preview_sql,
                validation_error=validation_error,
            )
            repaired_canonical_sql = repaired_preview_sql
            if repaired_preview_sql:
                repaired_preview_sql = self.resolve_sql_placeholders(repaired_preview_sql, body.relation_graph)
            if repaired_preview_sql and self._candidate_sql_is_valid(repaired_preview_sql):
                optimized_preview_sql = repaired_preview_sql
                if body.relation_graph and repaired_canonical_sql:
                    optimized_script_sql = self._firm_value_script(repaired_canonical_sql, body.relation_graph,
                        self._resolved_placeholder_sql(body.relation_graph))
                optimized_generated_sql = self._rebuild_insert_sql(
                    generated_sql,
                    repaired_preview_sql,
                )
                optimized = True
                review_kind = "repair"
                syntax_valid = True
                execution_ready = True
                review_agent = "SNOWFLAKE_EXECUTOR"
                review_summary = repair_summary
                warnings.append(
                    "Cortex Analyst could not complete the SQL review request, so Snowflake validation generated a suggested repair for your approval."
                )

        if validation_error and not optimized_preview_sql and body.attempt_ai_repair:
            repaired_preview_sql, repair_summary = self._attempt_cortex_sql_repair(
                body,
                body.canonical_preview_sql or preview_sql,
                validation_error=validation_error,
            )
            repaired_canonical_sql = repaired_preview_sql
            missing_bindings = {name.upper() for name in self._placeholders_in_sql(body.canonical_preview_sql or "")} - {
                name.upper() for name in self._placeholders_in_sql(repaired_canonical_sql or "")}
            if repaired_preview_sql:
                repaired_preview_sql = self.resolve_sql_placeholders(repaired_preview_sql, body.relation_graph)
            if repaired_preview_sql and not missing_bindings and self._candidate_sql_is_valid(repaired_preview_sql):
                optimized_preview_sql = repaired_preview_sql
                if body.relation_graph and repaired_canonical_sql:
                    optimized_script_sql = self._firm_value_script(repaired_canonical_sql, body.relation_graph,
                        self._resolved_placeholder_sql(body.relation_graph))
                optimized_generated_sql = self._rebuild_insert_sql(generated_sql, repaired_preview_sql)
                optimized = True
                review_kind = "repair"
                syntax_valid = True
                execution_ready = True
                review_agent = "CORTEX_SQL_REPAIR"
                review_summary = repair_summary
                warnings.append(
                    "The AI repair was validated by Snowflake and is available for explicit review and approval."
                )

        if validation_error and not optimized_preview_sql:
            warnings.append(
                "Snowflake validation could not prepare a safe repaired SQL automatically. Review the validation issue and adjust the mapping SQL before running preview."
            )
            review_summary = f"Snowflake validation found an issue that still needs attention: {validation_error}"
            syntax_valid = False
            execution_ready = False

        repair_options = self._build_repair_options(
            validation_error=validation_error,
            has_suggested_sql=optimized_preview_sql is not None,
        )

        return MappingSqlReviewResponse(
            valid=syntax_valid,
            optimized_script_sql=optimized_script_sql,
            original_script_sql=self._firm_value_script(body.canonical_preview_sql, body.relation_graph,
                self._resolved_placeholder_sql(body.relation_graph)) if body.canonical_preview_sql and body.relation_graph else None,
            review_agent=review_agent,
            syntax_valid=syntax_valid,
            execution_ready=execution_ready,
            review_summary=review_summary,
            validation_error=validation_error,
            review_kind=review_kind,
            optimized=optimized,
            requires_approval=optimized and optimized_preview_sql is not None,
            original_preview_sql=preview_sql,
            original_generated_sql=generated_sql,
            optimized_preview_sql=optimized_preview_sql,
            optimized_generated_sql=optimized_generated_sql,
            semantic_view_name=body.semantic_view_name,
            warnings=warnings,
            repair_options=repair_options,
        )

    def _undefined_value_review(
        self,
        body: MappingSqlReviewRequest,
        preview_sql: str,
        generated_sql: str,
    ) -> MappingSqlReviewResponse | None:
        """Stop before Snowflake when the SQL still uses an undefined firm value.

        The project's firm values are resolved into the SQL before review, so a
        ``$Name`` left over is not defined for this project. Snowflake could only
        report it as a missing session variable.
        """
        undefined = sorted(self._placeholders_in_sql(preview_sql), key=str.upper)
        if not undefined:
            return None
        message = (
            f"Firm value {', '.join(undefined)} is not defined for this project. "
            "Add it under the project's firm values, or remap the targets that use it, "
            "then validate again."
        )
        return MappingSqlReviewResponse(
            valid=False,
            review_agent="WORKBENCH_COMPILER",
            syntax_valid=False,
            execution_ready=False,
            review_summary=message,
            validation_error=message,
            original_preview_sql=preview_sql,
            original_generated_sql=generated_sql,
            semantic_view_name=body.semantic_view_name,
            warnings=["Snowflake validation was not run because firm values are missing."],
            repair_options=[
                {
                    "code": "resolve_value_binding",
                    "title": f"Define the firm value {placeholder}",
                    "description": (
                        "Add this firm value to the project, or open the mapping row and map "
                        "the target to a source column."
                    ),
                    "action": "open_mapping",
                    "identifier": placeholder,
                }
                for placeholder in undefined
            ] + [
                option
                for option in self._build_repair_options(
                    validation_error=message, has_suggested_sql=False
                )
                if option["code"] == "edit_sql"
            ],
        )

    @measured("mapping_sql.compile.total")
    def compile(self, body: MappingSqlCompileRequest) -> MappingSqlCompileResponse:
        """Compile the UI/agent relation graph into a single query namespace."""
        # Exact completed-precedent reuse is a separate, hash-bound compiler
        # path. It verifies the current target, source graph and every mapped
        # decision before restoring the accepted query shaping.
        if body.accepted_precedent_sttm_id and body.accepted_precedent_sql_hash:
            return self._compile_accepted_precedent(body)
        graph = body.relation_graph
        nodes = {node.relation_id: node for node in graph.nodes}
        if not nodes:
            raise ValueError("The relation graph has no source nodes.")
        if len(nodes) != len(graph.nodes):
            raise ValueError("Relation IDs must be unique.")
        # Opaque workspace IDs are exact. Only legacy unquoted physical FQNs
        # admit SQL-style case folding; occurrence IDs can encode quoted aliases.
        nodes_by_upper_id = {
            relation_id.upper(): relation_id for relation_id, node in nodes.items()
            if node.table and relation_id == node.table.qualified_name
            and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*', relation_id)
        }
        normalized_edges: list[RelationEdge] = []
        for edge in graph.edges:
            left_id = edge.left_relation_id if edge.left_relation_id in nodes else nodes_by_upper_id.get(edge.left_relation_id.upper())
            right_id = edge.right_relation_id if edge.right_relation_id in nodes else nodes_by_upper_id.get(edge.right_relation_id.upper())
            if left_id is None or right_id is None:
                missing = edge.left_relation_id if left_id is None else edge.right_relation_id
                raise ValueError(
                    f"Join edge {edge.edge_id} references an undefined relation: {missing}"
                )
            normalized_edges.append(
                edge.model_copy(
                    update={"left_relation_id": left_id, "right_relation_id": right_id}
                )
            )
        definitions: dict[str, RelationNode] = {}
        for node in graph.nodes:
            if not node.definition_relation_id:
                continue
            definition = nodes.get(node.definition_relation_id)
            if (
                node.kind == RelationNodeKind.PHYSICAL_TABLE or node.sql_text or node.physical_view_name
                or definition is None or definition.kind == RelationNodeKind.PHYSICAL_TABLE
                or definition.definition_relation_id or not (definition.sql_text or definition.physical_view_name)
            ):
                raise ValueError(f"Derived relation {node.relation_id} has an invalid shared definition.")
            definitions[node.relation_id] = definition
            nodes[node.relation_id] = node.model_copy(update={"output_columns": definition.output_columns})
        graph = graph.model_copy(update={"edges": normalized_edges, "nodes": list(nodes.values())})

        aliases: dict[str, str] = {}
        alias_to_id: dict[str, str] = {}
        cte_alias_to_id: dict[str, str] = {}
        shared_definition_ids = {definition.relation_id for definition in definitions.values()}
        for node in graph.nodes:
            alias = self._safe_sql_identifier(node.alias, label="relation alias")
            alias_key = self._sql_alias_key(alias)
            aliases[node.relation_id] = alias
            # WITH names and outer occurrence aliases occupy different namespaces.
            if node.kind != RelationNodeKind.PHYSICAL_TABLE and not node.definition_relation_id:
                if alias_key in cte_alias_to_id:
                    raise ValueError(f"Duplicate CTE definition alias: {alias}")
                cte_alias_to_id[alias_key] = node.relation_id
            if node.relation_id not in shared_definition_ids:
                if alias_key in alias_to_id:
                    raise ValueError(f"Duplicate relation alias: {alias}")
                alias_to_id[alias_key] = node.relation_id

        bindings = {item.binding_id: item for item in graph.value_bindings}
        # Agents naturally refer to a placeholder by its contract value
        # (for example "$TransactionFirmID"), while the UI persists a stable
        # binding_id (for example "canonical-TransactionFirmID"). Both identify
        # the same binding. Accept the value as an alias only when it is unique;
        # ambiguous values still fail closed below.
        bindings_by_value: dict[str, Any] = {}
        ambiguous_binding_values: set[str] = set()
        for binding in graph.value_bindings:
            value = str(binding.value or "").strip()
            if not value:
                continue
            if value in bindings_by_value and bindings_by_value[value].binding_id != binding.binding_id:
                previous = bindings_by_value[value]
                if (previous.resolved_value, previous.data_type, previous.resolution_status) != (
                    binding.resolved_value, binding.data_type, binding.resolution_status
                ):
                    ambiguous_binding_values.add(value)
            else:
                bindings_by_value[value] = binding
        for value in ambiguous_binding_values:
            bindings_by_value.pop(value, None)
        for value, binding in bindings_by_value.items():
            bindings.setdefault(value, binding)
        resolved_placeholders = self._resolved_placeholder_sql(graph)
        body, binding_notes = self._bind_connected_cte_outputs(body.model_copy(update={"relation_graph": graph}), nodes, alias_to_id)
        body, passthrough_notes = self._bind_unjoined_passthrough_bases(body, nodes)
        binding_notes = [*binding_notes, *passthrough_notes]
        unresolved_placeholders: set[str] = set()
        required_relation_ids: set[str] = set()
        select_items: list[str] = []
        target_columns: list[str] = []
        target_relation_ids: dict[str, set[str]] = {}

        for mapping in body.mappings:
            if str(mapping.status or "MAPPED").upper() not in {"MAPPED", "COMPLETE", "ACCEPTED"}:
                raise ValueError(f"Target {mapping.target_column} is not mapped.")
            target = self._target_sql_identifier(mapping)
            selected_sources = mapping.source_columns or ([mapping.source_column] if mapping.source_column else [])
            dependencies = list(dict.fromkeys([*mapping.source_dependencies, *selected_sources]))
            target_relation_ids[mapping.target_column] = set()
            for dependency in dependencies:
                relation_id = self._resolve_dependency_relation(
                    dependency,
                    nodes,
                    alias_to_id,
                    nodes_by_upper_id=nodes_by_upper_id,
                )
                if relation_id is None:
                    raise ValueError(
                        f"Undefined relation or alias in dependency: {dependency} "
                        f"(target: {mapping.target_column})"
                    )
                required_relation_ids.add(relation_id)
                target_relation_ids[mapping.target_column].add(relation_id)

            mapping_bindings = []
            for binding_id in mapping.value_binding_ids:
                binding = bindings.get(binding_id)
                if binding is None:
                    raise ValueError(f"Undefined Value binding: {binding_id}")
                mapping_bindings.append(binding)
                if (
                    binding.is_placeholder
                    and binding.resolution_status.lower() not in {"resolved", "project_attribute"}
                    and str(binding.value or "").strip().upper() not in resolved_placeholders
                ):
                    unresolved_placeholders.add(binding.value)

            if mapping.mapping_mode in {"constant", "attribute"}:
                value = mapping.constant_value
                if mapping.mapping_mode == "attribute" and mapping.attribute_name:
                    value = "$" + mapping.attribute_name.strip().lstrip("$")
                    if not self._is_placeholder(value):
                        raise ValueError(f"Target {mapping.target_column} has an invalid Firm Value name.")
                    if value.upper() not in resolved_placeholders:
                        for binding in mapping_bindings:
                            if (binding.allow_project_specific_value and binding.resolved_value is not None
                                    and binding.resolution_status.lower() in {"resolved", "project_attribute"}
                                    and str(binding.attribute_name or "").strip().lstrip("$").upper() == value[1:].upper()):
                                resolved_placeholders[value.upper()] = self._compile_constant(binding.resolved_value, binding.data_type)
                                break
                placeholder = str(value or "").strip()
                expression = self._compile_constant(value, mapping.target_type)
                if self._is_placeholder(placeholder) and placeholder.upper() not in resolved_placeholders:
                    unresolved_placeholders.add(placeholder)
            else:
                expression = (mapping.expression or "").strip()
                if expression:
                    self._reject_query_level_expression(expression, target=mapping.target_column)
                    if not valid_attribute_expression(expression):
                        raise ValueError(f"Target {mapping.target_column} requires an executable attribute expression, not a rule label or query.")
                    expression = self._bind_source_placeholder(expression, dependencies)
                else:
                    rule = str(mapping.rule or "").strip().upper()
                    if rule not in {"", "DIRECT", "IDENTITY"}:
                        raise ValueError(f"Target {mapping.target_column} requires a SQL expression for {mapping.rule}.")
                    if mapping.source_column:
                        if "," in mapping.source_column:
                            raise ValueError(f"Target {mapping.target_column} selects multiple sources and requires a transformation expression.")
                        expression = mapping.source_column
                    elif len(selected_sources) == 1:
                        expression = selected_sources[0]
                    elif not selected_sources and len(dependencies) == 1:
                        expression = dependencies[0]
                    else:
                        raise ValueError(f"Target {mapping.target_column} requires one explicitly selected source or a transformation expression.")
            # Firm values stay as $Name here; the whole query is resolved once at
            # the end, so the script form can keep the names.
            expression = self._normalize_expression_namespace(expression, nodes, aliases)
            try:
                expression = self._normalize_legacy_expression_aliases(
                    expression, nodes, alias_to_id, aliases
                )
                expression = self._bind_physical_column_case(expression, nodes, alias_to_id)
            except (ParseError, TokenError) as exc:
                raise ValueError(
                    f"Invalid mapping expression syntax (target: {mapping.target_column}). "
                    "Check literal quoting and expression syntax."
                ) from exc
            self._validate_expression_aliases(expression, alias_to_id, nodes)
            # Expressions can reference a relation that was omitted from the
            # explicit dependency list. Once the qualifier is validated, make
            # that relation part of the join plan as well.
            required_relation_ids.update(
                self._expression_relation_ids(expression, alias_to_id)
            )
            target_relation_ids[mapping.target_column].update(self._expression_relation_ids(expression, alias_to_id))
            select_items.append(f"  {expression} AS {target}")
            target_columns.append(target)

        driving_id = body.driving_relation_id
        if driving_id and driving_id not in nodes:
            driving_id = nodes_by_upper_id.get(driving_id.upper())
        if body.driving_relation_id and not driving_id:
            raise ValueError(f"Driving relation does not exist: {body.driving_relation_id}")
        if not driving_id:
            driving_id = next((node.relation_id for node in graph.nodes if node.relation_id in required_relation_ids), graph.nodes[0].relation_id)
        required_relation_ids.add(driving_id)

        # Prepared joins define the population even when no projected target
        # reads their columns (including filters and fanout). Do not prune them.
        edges = list(graph.edges)
        required_relation_ids.update(
            relation_id for edge in edges
            for relation_id in (edge.left_relation_id, edge.right_relation_id)
        )
        connected_ids, ordered_edges = self._connected_join_plan(driving_id, required_relation_ids, edges)
        disconnected = required_relation_ids - connected_ids
        if disconnected:
            inherited_ids = {edge.edge_id for edge in edges}
            # A newly inherited edge may connect an ancestor used by another
            # derived source, so retry within a strict graph-sized bound.
            for _ in range(len(nodes)):
                inherited = self._lineage_inherited_edges(
                    disconnected_ids=disconnected,
                    nodes=nodes,
                    edges=graph.edges,
                    connected_ids=connected_ids,
                    existing_edge_ids=inherited_ids,
                )
                if not inherited:
                    break
                inherited_ids.update(edge.edge_id for edge in inherited)
                edges = edges + inherited
                connected_ids, ordered_edges = self._connected_join_plan(
                    driving_id, required_relation_ids, edges
                )
                disconnected = required_relation_ids - connected_ids
                if not disconnected:
                    break
        if disconnected:
            joined_relations = connected_ids
            disconnected_labels = []
            for relation_id in sorted(disconnected):
                node = nodes[relation_id]
                label = (
                    node.table.qualified_name
                    if node.table is not None
                    else node.physical_view_name
                    or node.relation_id
                )
                alias = aliases.get(relation_id)
                if alias and alias not in label:
                    label = f"{label} ({alias})"
                unjoined_bases = [
                    (
                        nodes[base_id].table.qualified_name
                        if nodes[base_id].table is not None
                        else base_id
                    )
                    for base_id in node.base_relation_ids
                    if base_id in nodes
                    and base_id not in joined_relations
                    and base_id != relation_id
                ]
                if unjoined_bases:
                    label = f"{label} - built on unjoined " + ", ".join(
                        sorted(unjoined_bases)
                    )
                disconnected_labels.append(label)
            driver_label = aliases.get(driving_id, driving_id)
            driver_hint = ""
            derived_candidates = [node for node in graph.nodes
                                  if node.relation_id in disconnected and driving_id in node.base_relation_ids]
            if derived_candidates:
                candidate_labels = ", ".join(aliases.get(node.relation_id, node.relation_id) for node in derived_candidates)
                driver_hint = (
                    f" Current driver is {driver_label}. Derived sources {candidate_labels} read this base internally; "
                    "that lineage is not an outer join. If the derived output defines the mapping population, "
                    "select it as the driver in Selection and review any mappings still bound to its base table. "
                    "Changing the driver can change filters and row grain; existing mappings were not changed."
                )
            raise ValueError(
                "Required relations are disconnected from the driving relation: "
                + "; ".join(disconnected_labels)
                + ". Add validated relation edges from the driving graph to these relations, "
                "or remap the affected targets to outputs already produced by a connected derived source."
                + driver_hint
                + ' Affected targets: ' + ', '.join(target for target, relations in target_relation_ids.items() if relations & disconnected)
            )

        # The join plan can attach relations no column reads (they sit on a path
        # or are adjacent to it); each joined derived relation needs its CTE too.
        used_ids = required_relation_ids | connected_ids
        cte_ids = (used_ids - definitions.keys()) | {
            definitions[relation_id].relation_id for relation_id in used_ids if relation_id in definitions
        }
        cte_nodes = self._ordered_cte_nodes(graph.nodes, cte_ids)
        def render_relation(relation_id: str) -> str:
            node = nodes[relation_id]
            definition = definitions.get(relation_id, node)
            return self._relation_sql(node, aliases, body.self_contained_derived, definition)

        cte_lines: list[str] = []
        for node in cte_nodes:
            if not body.self_contained_derived and node.physical_view_name:
                continue
            if not node.sql_text:
                if node.physical_view_name:
                    continue
                raise ValueError(f"Derived relation {node.relation_id} has no saved SQL or physical view.")
            inner_sql = self._normalize_sql(node.sql_text).rstrip(";")
            if not inner_sql:
                raise ValueError(f"Derived relation {node.relation_id} has empty saved SQL.")
            cte_lines.append(f"{aliases[node.relation_id]} AS (\n{inner_sql}\n)")

        from_lines = [f"FROM {render_relation(driving_id)}"]
        joined = {driving_id}
        for edge in ordered_edges:
            left_joined = edge.left_relation_id in joined
            attach_id = edge.right_relation_id if left_joined else edge.left_relation_id
            join_type = self._normalize_join_type(edge.join_type)
            if not left_joined:
                join_type = self._reverse_join_type(join_type)
            predicates: list[tuple[str, str]] = []
            for index, condition in enumerate(edge.conditions):
                left_alias = aliases[edge.left_relation_id]
                right_alias = aliases[edge.right_relation_id]
                left_column = self._safe_sql_identifier(condition.left_column, label="join column")
                right_column = self._safe_sql_identifier(condition.right_column, label="join column")
                operator = condition.operator.strip().upper()
                if operator not in {"=", "!=", "<>", "<", "<=", ">", ">="}:
                    raise ValueError(f"Unsupported join operator: {condition.operator}")
                predicates.append((
                    join_connector(condition.connector, applies=index > 0),
                    f"{left_alias}.{left_column} {operator} {right_alias}.{right_column}",
                ))
            # Uploaded scripts can leave commented-out SQL on the last join
            # (for example a disabled "-- WHERE (...)"); comments never execute.
            additional_predicate = self._strip_sql_comments(edge.additional_predicate or "").strip()
            if additional_predicate:
                self._reject_query_level_expression(additional_predicate, target="join predicate")
                self._validate_expression_aliases(additional_predicate, alias_to_id, nodes)
                predicate_relations = self._expression_relation_ids(additional_predicate, alias_to_id)
                unavailable = predicate_relations - joined - {attach_id}
                if unavailable:
                    raise ValueError(f"Join edge {edge.edge_id} references relations not yet joined: {', '.join(sorted(unavailable))}")
                predicates.append(("AND", f"({additional_predicate})"))
            if not predicates:
                raise ValueError(f"Join edge {edge.edge_id} has no conditions.")
            on_predicate = predicates[0][1]
            for connector, predicate in predicates[1:]:
                on_predicate = f"{on_predicate}\n  {connector} {predicate}"
            from_lines.append(
                f"{join_type} JOIN {render_relation(attach_id)}\n"
                f"  ON {on_predicate}"
            )
            joined.add(attach_id)

        for expression in (
            body.where_predicates
            + body.group_by_expressions
            + body.qualify_predicates
            + body.order_by_expressions
        ):
            self._reject_query_level_expression(expression, target="query-shaping expression")

        query_lines: list[str] = []
        if cte_lines:
            query_lines.extend(["WITH", ",\n".join(cte_lines)])
        query_lines.extend(["SELECT", ",\n".join(select_items), *from_lines])
        if body.where_predicates:
            query_lines.extend(["WHERE", "  " + "\n  AND ".join(body.where_predicates)])
        if body.group_by_expressions:
            query_lines.extend(["GROUP BY", "  " + ",\n  ".join(body.group_by_expressions)])
        if body.qualify_predicates:
            query_lines.extend(["QUALIFY", "  " + "\n  AND ".join(body.qualify_predicates)])
        if body.order_by_expressions:
            query_lines.extend(["ORDER BY", "  " + ",\n  ".join(body.order_by_expressions)])
        if graph.query_modifiers:
            query = parse_one("\n".join(query_lines), read="snowflake")
            for modifier, clause in graph.query_modifiers.items():
                if modifier not in {"having", "qualify", "distinct", "limit", "offset"}:
                    raise ValueError(f"Unsupported query modifier: {modifier}")
                probe_sql = f"SELECT {clause} 1" if modifier == "distinct" else f"SELECT 1 {clause}"
                probes = parse(probe_sql, read="snowflake")
                if len(probes) != 1 or not isinstance(probes[0], exp.Select):
                    raise ValueError(f"Invalid {modifier} clause")
                probe = probes[0]
                allowed = {"expressions", modifier}
                if any(value not in (None, False, []) and key not in allowed for key, value in probe.args.items()):
                    raise ValueError(f"The {modifier} clause contains another query clause")
                expression = probe.args.get(modifier)
                if expression is None:
                    raise ValueError(f"Missing {modifier} clause")
                if modifier == "qualify" and query.args.get("qualify") is not None:
                    expression = exp.Qualify(this=exp.and_(query.args["qualify"].this, expression.this))
                query.set(modifier, expression.copy())
            query_lines = [query.sql(dialect="snowflake", pretty=True)]
        # Readable relation names (contacts, addresses_one_per_contacts) instead of
        # the workspace's digest aliases, in every SQL form returned.
        display_aliases = self._display_aliases(graph.nodes)
        canonical_sql = self._bind_physical_column_case(
            "\n".join(query_lines), nodes, alias_to_id, outer_query=True
        )
        canonical_sql = self._with_display_aliases(canonical_sql, display_aliases)
        canonical_sql = self._render_imported_ctes(canonical_sql, cte_nodes, aliases)
        # Preview and validation run one statement, so firm values are inlined.
        preview_sql = self._substitute_placeholders(canonical_sql, resolved_placeholders)
        # A name left anywhere in the query (custom transformation, filter, CTE) would
        # run as an undefined session variable or load the literal name; block it.
        unresolved_placeholders.update(self._placeholders_in_sql(preview_sql))
        generated_sql = preview_sql
        script_sql: str | None = None
        if body.target_table:
            target_name = body.target_table.qualified_name
            generated_sql = (
                f"INSERT INTO {target_name} (\n  "
                + ",\n  ".join(target_columns)
                + f"\n)\n{preview_sql};"
            )
        script_sql = self._firm_value_script(canonical_sql, graph, resolved_placeholders)

        ready = not unresolved_placeholders
        warnings: list[str] = list(binding_notes)
        grain_status = "not_checked"
        if body.target_grain:
            source_grain = nodes[driving_id].grain
            grain_status = "unknown" if not source_grain else (
                "compatible" if source_grain.strip().casefold() == body.target_grain.strip().casefold() else "requires_review"
            )
            if grain_status != "compatible":
                ready = False
                warnings.append("Confirm that the prepared source returns one row per target entity. "
                                "The compiler has not changed the prepared driver, filters or deduplication rules.")
        if unresolved_placeholders:
            warnings.append(
                "Resolve project-specific Value placeholders before execution: "
                + ", ".join(sorted(unresolved_placeholders))
                + ". Add them as project firm values or map the targets to a source."
            )
            if not body.allow_unresolved_placeholders:
                ready = False
        if body.validate_with_explain and ready:
            self._compile_preview_sql(preview_sql)

        return MappingSqlCompileResponse(
            valid=True,
            ready=ready,
            preview_sql=preview_sql,
            generated_sql=generated_sql,
            script_sql=script_sql,
            canonical_preview_sql=canonical_sql,
            grain_validation=grain_status,
            relation_aliases=aliases,
            required_relation_ids=sorted(required_relation_ids),
            unresolved_placeholders=sorted(unresolved_placeholders),
            warnings=warnings,
            input_hash=body.input_hash,
        )

    def validate_publication(self, snapshot: dict[str, Any], *, project_attributes: list[Any],
                             project_id: str) -> dict[str, Any]:
        """Validate the captured artifact, not browser approval flags or a row subset."""
        if self._session is None:
            raise ValueError("Publication requires a validation session.")
        graph = self.with_project_values(
            RelationGraphContext.model_validate(snapshot.get("relation_graph") or {}), project_attributes,
        )
        # Older publication graphs can recover the import's exact lexical definition
        # from the durable derived-source snapshot, without consulting a later draft.
        imported = {str(item.get('id')): item for item in snapshot.get('derived_sources') or [] if isinstance(item, dict)}
        graph = graph.model_copy(update={'nodes': [node.model_copy(update={
            'definition_sql': node.definition_sql or imported.get(node.relation_id, {}).get('definition_sql'),
            'query_scope': node.query_scope or imported.get(node.relation_id, {}).get('query_scope'),
        }) for node in graph.nodes]})
        selected_sources = snapshot.get("source_tables") or []
        from app.schema.common import TableRef
        selected_names = set().union(*(self._physical_dependencies(
            "SELECT 1 FROM " + TableRef.model_validate(table).qualified_name) for table in selected_sources))
        allowed_names = self._publication_source_dependencies(snapshot, graph, selected_names)
        filters = snapshot.get("filters") or {}
        if not isinstance(filters, dict):
            raise ValueError("Invalid publication population context.")
        if filters.get("query_modifiers", graph.query_modifiers) != graph.query_modifiers:
            raise ValueError("Publication query modifiers disagree with the current graph.")
        rows = snapshot.get("mapping_rows")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Publication requires mapping row definitions.")
        mappings = []
        for row in rows:
            # Untouched target placeholders are intentionally outside partial publication.
            # A populated invalid draft must never disappear merely because of its status.
            concrete = any(row.get(key) not in (None, "", []) for key in (
                "source_column", "source_columns", "expression", "attribute_name", "constant_value",
                "natural_language_rule", "source_dependencies", "value_binding_ids",
            )) or row.get("constant_value") is not None or row.get("mapping_mode") in {"constant", "attribute"} or str(row.get("rule") or "").strip().upper() not in {"", "DIRECT", "IDENTITY", "SELECT...", "VALUE"}
            if not concrete:
                if str(row.get("status") or "").upper() in {"MAPPED", "COMPLETE", "ACCEPTED"}:
                    raise ValueError("A published row has no concrete definition.")
                continue
            value = {**row, "status": "MAPPED"}  # The compiler, never a client status, decides validity.
            if value.get("mapping_mode") == "attribute":
                name = str(value.get("attribute_name") or "").strip().lstrip("$")
                if not name or str(value.get("constant_value") or "").strip().upper() != f"${name}".upper():
                    raise ValueError("Project Value name and placeholder disagree.")
            if value.get("mapping_mode") in {"attribute", "constant"}:
                if value.get("constant_value") is None:
                    raise ValueError("A Value mapping is missing its value.")
                binding_id = f"value:{row.get('id')}"
                binding = next((item for item in graph.value_bindings if item.binding_id == binding_id), None)
                if binding is None or binding.value != str(value["constant_value"]):
                    raise ValueError("A Value mapping has no matching row-owned binding.")
                value["value_binding_ids"] = [binding_id]
            mappings.append(MappingSqlMappingItem.model_validate(value))
        if not mappings:
            raise ValueError("Publication requires at least one concrete mapping.")
        targets = [self._target_sql_identifier(item) for item in mappings]
        if len({self._sql_alias_key(item) for item in targets}) != len(targets):
            raise ValueError("Publication requires unique target columns.")
        target = snapshot.get("target_table")
        if not target:
            raise ValueError("Publication requires a target table.")
        compiled = self.compile(MappingSqlCompileRequest(
            relation_graph=graph, mappings=mappings, target_table=target, project_id=project_id,
            driving_relation_id=snapshot.get("driving_relation_id"),
            where_predicates=[filters["filter_sql"]] if filters.get("filter_sql") else [],
            group_by_expressions=[filters["group_by_sql"]] if filters.get("group_by_sql") else [],
            order_by_expressions=[filters["order_by_sql"]] if filters.get("order_by_sql") else [],
            validate_with_explain=False, allow_unresolved_placeholders=False,
        ))
        if not compiled.valid or not compiled.ready or compiled.unresolved_placeholders:
            raise ValueError("The current publication mapping is not compiler-ready.")
        use_compiled = snapshot.get('publication_sql_source') == 'compiled'
        artifact = str((snapshot.get('compiled_mapping_sql') if use_compiled else None)
                       or snapshot.get("raw_mapping_sql") or snapshot.get("mapping_sql")
                       or snapshot.get("compiled_mapping_sql") or "").strip()
        if not artifact:
            raise ValueError("Publication SQL is missing; compile the current mapping first.")
        if not use_compiled and snapshot.get("raw_mapping_sql") and snapshot.get("mapping_sql"):
            if self._artifact_tree(snapshot["raw_mapping_sql"]) != self._artifact_tree(snapshot["mapping_sql"]):
                raise ValueError("Raw and current publication SQL disagree.")
        resolved = self._resolve_publication_sources(self.resolve_sql_placeholders(artifact, graph), allowed_names)
        if self._placeholders_in_sql(resolved):
            raise ValueError("Publication SQL contains unresolved project Values.")
        if not self._physical_dependencies(resolved).issubset(allowed_names):
            raise ValueError("Publication SQL reads a source outside the current selection and selected CTE lineage.")
        tree = self._artifact_tree(resolved)
        from app.core.upload_reference_status import UploadLookupContext
        lookup = UploadLookupContext(self._session)
        expected = self._resolve_publication_sources(compiled.generated_sql, allowed_names)
        if isinstance(tree, exp.Insert):
            if not self._publication_queries_match(resolved, expected, lookup, allowed_names):
                raise ValueError("Publication SQL does not match the current mapping and population. Recompile or synchronize SQL edits.")
            query_sql = parse_one(resolved, read="snowflake").expression.sql(dialect="snowflake")
        elif isinstance(tree, exp.Query):
            expected = self._resolve_publication_sources(compiled.preview_sql, allowed_names)
            if not self._publication_queries_match(resolved, expected, lookup, allowed_names):
                raise ValueError("Publication SQL does not match the current mapping and population. Recompile or synchronize SQL edits.")
            query_sql = resolved
        else:
            raise ValueError("Publication requires one mapping SELECT or INSERT statement.")
        preview = snapshot.get("mapping_preview_sql")
        if preview:
            preview = self._resolve_publication_sources(self.resolve_sql_placeholders(preview, graph), allowed_names)
            if not self._publication_queries_match(preview, query_sql, lookup, allowed_names):
                raise ValueError("Publication preview SQL does not match the published SQL.")
        # The UI displays the extraction script (SET Values + SELECT), while
        # generated_sql is the optional execution INSERT. Capture the exact
        # displayed script only after checking every statement against this
        # server-compiled graph. Raw uploaded SQL remains separate provenance.
        expected_display = compiled.script_sql or compiled.preview_sql
        display_sql = str(snapshot.get('compiled_mapping_script_sql')
                          or snapshot.get('compiled_mapping_preview_sql') or '').strip()
        if display_sql:
            expected_statements = [item for item in parse(expected_display, read='snowflake') if item is not None]
            actual_statements = [item for item in parse(display_sql, read='snowflake') if item is not None]
            if (len(expected_statements) != len(actual_statements)
                    or any(self._artifact_tree(actual.sql(dialect='snowflake')) != self._artifact_tree(expected.sql(dialect='snowflake'))
                           for actual, expected in zip(actual_statements, expected_statements))):
                raise ValueError('Displayed SQL is stale or differs from the current mapping. Recompile before publishing.')
        else:
            display_sql = expected_display
        self._compile_preview_sql(query_sql)
        # Publication stores definitions in metadata. EXPLAIN INSERT requires
        # target-write privileges even though it inserts no rows. Validate only
        # the exact SELECT here; target DML privileges belong to execution.
        return {"sql": resolved, "preview_sql": query_sql, "display_sql": display_sql,
                "validation_kind": "read_only_definition", "execution_permissions_validated": False,
                "context_hash": hashlib.sha256(json.dumps({"graph": graph.model_dump(mode="json"),
                    "mappings": [item.model_dump(mode="json") for item in mappings], "filters": filters,
                    "target": target, "project_id": project_id}, sort_keys=True).encode()).hexdigest()}

    def _publication_queries_match(self, left: str, right: str, lookup, allowed_names: set[str]) -> bool:
        if self._artifact_tree(left) == self._artifact_tree(right):
            return True
        from app.core.sql_parser import bind_upload_where
        from app.core.upload_reference_status import qualified_identifier

        def bind_where(sql: str) -> str:
            tree = parse_one(sql, read="snowflake")
            query = tree.expression if isinstance(tree, exp.Insert) else tree
            where = query.args.get("where") if isinstance(query, exp.Select) else None
            if where is None:
                return sql
            parsed = {"preview_sql": query.sql(dialect="snowflake"), "outer_where_sql": where.this.sql(dialect="snowflake")}
            binding = bind_upload_where(parsed, [])
            diagnostics = binding.get("source_clause_diagnostics", [])
            if diagnostics and all(item["reason"] == "input_columns_unavailable" for item in diagnostics):
                dependencies = sorted(self._physical_dependencies(sql))
                references = []
                for identity in dependencies:
                    parts = tuple(json.loads(identity))
                    if identity not in allowed_names or len(parts) != 3:
                        return sql
                    if lookup.calls >= 6 and parts not in lookup.catalog:
                        lookup.next_pass()
                    lookup.describe(parts)
                    if parts in lookup.columns:
                        references.append({"raw_identifier": qualified_identifier(parts), "reference_role": "source",
                                           "catalog_status": "available", "catalog_columns": lookup.columns[parts]})
                binding = bind_upload_where(parsed, references)
            predicate = binding.get("bound_where_sql")
            if not predicate:
                return sql
            where.set("this", parse_one(predicate, read="snowflake"))
            return tree.sql(dialect="snowflake")

        return self._artifact_tree(bind_where(left)) == self._artifact_tree(bind_where(right))

    @staticmethod
    def _resolve_publication_sources(sql: str, allowed_names: set[str], *, parent_aliases=()) -> str:
        """Qualify only physical names with one verified selected catalog identity."""
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
        from sqlglot.optimizer.scope import traverse_scope
        tree = normalize_identifiers(parse_one(sql, read='snowflake'), dialect='snowflake')
        catalog = [json.loads(name) for name in allowed_names]
        changed = False
        for scope in traverse_scope(tree):
            for table in scope.tables:
                if not isinstance(scope.sources.get(table.alias_or_name), exp.Table):
                    continue
                parts = [part.name for part in table.parts]
                if len(parts) >= 3 or (len(parts) == 1 and parts[0] in parent_aliases):
                    continue
                matches = [candidate for candidate in catalog if candidate[-len(parts):] == parts]
                if len(matches) != 1:
                    raise ValueError('Publication source is absent or ambiguous in the selected catalog: ' + table.sql(dialect='snowflake'))
                changed = True
                qualified = exp.Table(this=exp.to_identifier(matches[0][-1], quoted=True),
                    db=exp.to_identifier(matches[0][-2], quoted=True), catalog=exp.to_identifier(matches[0][-3], quoted=True))
                for key in ('this', 'db', 'catalog'):
                    table.set(key, qualified.args[key])
        return tree.sql(dialect='snowflake') if changed else sql

    @staticmethod
    def _physical_dependencies(sql: str, *, parent_aliases: set[str] | None = None) -> set[str]:
        """Read all physical sources, including nested/unused CTEs, not INSERT targets."""
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
        from sqlglot.optimizer.scope import traverse_scope

        statements = parse(sql, read="snowflake")
        if len(statements) != 1 or statements[0] is None:
            raise ValueError("Publication requires exactly one SQL statement.")
        tree = normalize_identifiers(statements[0], dialect="snowflake")
        dependencies = set()
        for scope in traverse_scope(tree):
            for table in scope.tables:
                if not isinstance(scope.sources.get(table.alias_or_name), exp.Table):
                    continue  # This occurrence resolves to a local CTE, not a physical table.
                if not table.db and not table.catalog and table.name in (parent_aliases or set()):
                    continue
                if not all(isinstance(part, exp.Identifier) for part in table.parts):
                    raise ValueError("Publication source dependencies could not be resolved statically.")
                # Normalization folds unquoted names but preserves quoted case.
                dependencies.add(json.dumps([part.name for part in table.parts]))
        return dependencies

    @classmethod
    def _publication_source_dependencies(cls, snapshot: dict[str, Any], graph: RelationGraphContext,
                                         selected_names: set[str]) -> set[str]:
        from app.schema.common import TableRef

        records = {str(item.get("id")): item for item in (snapshot.get("derived_sources") or []) if isinstance(item, dict)}
        selected_ids = {key for key, item in records.items() if item.get("is_selected") is True}
        pending = list(selected_ids)
        while pending:
            record = records[pending.pop()]
            parents = set(record.get("parent_derived_source_ids") or [])
            if record.get("definition_source_id"):
                parents.add(record["definition_source_id"])
            for parent in parents:
                if parent not in records:
                    raise ValueError("Selected CTE lineage is missing a parent definition.")
                if parent not in selected_ids:
                    selected_ids.add(parent)
                    pending.append(parent)
        nodes = {node.relation_id: node for node in graph.nodes}
        allowed_names = set(selected_names)
        for node in graph.nodes:
            if node.table:
                dependencies = cls._physical_dependencies("SELECT 1 FROM " + node.table.qualified_name)
                if not dependencies.issubset(selected_names):
                    raise ValueError("Publication graph contains a source outside the current selection.")
            branch_names = set(selected_names)
            record = records.get(node.derived_source_id or node.relation_id)
            if node.definition_relation_id:
                definition = nodes.get(node.definition_relation_id)
                definition_record = records.get(definition.derived_source_id or definition.relation_id) if definition else None
                if (
                    not record or not record.get("is_selected") or not definition_record
                    or record.get("definition_source_id") != definition_record.get("id")
                    or str(definition_record.get("id")) not in selected_ids
                    or node.sql_text or node.physical_view_name
                ):
                    raise ValueError("Publication relation disagrees with its shared CTE definition.")
                continue
            if record and str(record.get("id")) in selected_ids:
                # Internal bases need not be outer selected tables. They must belong
                # to this exact selected branch, never another CTE's declared lineage.
                if node.sql_text:
                    if cls._artifact_tree(node.sql_text) != cls._artifact_tree(str(record.get("sql_text") or "")):
                        raise ValueError("Publication CTE disagrees with its selected source definition.")
                elif not node.physical_view_name or node.physical_view_name != record.get("physical_view_name"):
                    raise ValueError("Publication CTE has no matching selected source definition.")
                for table in record.get("base_source_tables") or []:
                    branch_names.update(cls._physical_dependencies("SELECT 1 FROM " + TableRef.model_validate(table).qualified_name))
                if node.physical_view_name and node.physical_view_name == record.get("physical_view_name"):
                    branch_names.update(cls._physical_dependencies("SELECT 1 FROM " + node.physical_view_name))
            parent_aliases = {cls._sql_alias_key(nodes[parent].alias) for parent in node.parent_relation_ids if parent in nodes}
            dependencies = cls._physical_dependencies(cls._resolve_publication_sources(node.sql_text, branch_names, parent_aliases=parent_aliases), parent_aliases=parent_aliases) if node.sql_text else set()
            if node.physical_view_name and not node.sql_text:
                dependencies.update(cls._physical_dependencies("SELECT 1 FROM " + node.physical_view_name))
            if not dependencies.issubset(branch_names):
                raise ValueError("Publication CTE reads a source outside the current selection and its own selected lineage.")
            allowed_names.update(branch_names)
        return allowed_names

    @staticmethod
    def _artifact_tree(sql: str) -> exp.Expression:
        """Conservative structural match; ignore formatting, not literals or population."""
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
        from sqlglot.optimizer.scope import traverse_scope

        statements = parse(sql, read="snowflake")
        if len(statements) != 1 or statements[0] is None:
            raise ValueError("Publication requires exactly one SQL statement.")
        tree = normalize_identifiers(statements[0], dialect="snowflake")
        # Resolve ownership before rewriting anything. scope.columns also contains
        # correlated child columns: visiting it directly would bind those twice.
        scopes = list(traverse_scope(tree))
        sources = {id(scope): dict(scope.selected_sources) for scope in scopes}
        aliases = {id(scope): {name: f"_publication_source_{scope_index}_{index}"
                   for index, name in enumerate(sources[id(scope)])}
                   for scope_index, scope in enumerate(scopes)}
        column_bindings = []
        safe_alias_match = True
        for scope in scopes:
            local_columns = {id(column) for column in [*scope.columns, *scope.stars]}
            for column in scope.find_all(exp.Column):
                if id(column) not in local_columns:
                    continue  # SELECT aliases in ORDER BY/GROUP BY are not sources.
                owner = scope
                if column.db or column.catalog:
                    continue  # Physical qualified identifiers retain their exact ownership.
                if column.table:
                    while column.table not in aliases[id(owner)]:
                        if not owner.can_be_correlated or owner.parent is None:
                            owner = None
                            break
                        owner = owner.parent
                    if owner is None:
                        continue  # Keep unresolved references exact; EXPLAIN still checks them.
                    binding = aliases[id(owner)][column.table]
                elif len(aliases[id(scope)]) == 1 and not scope.can_be_correlated:
                    binding = next(iter(aliases[id(scope)].values()))
                else:
                    # A CTE's explicit output schema can disambiguate an imported
                    # unqualified projection. Original SQL is compiled before capture,
                    # so a competing physical column still fails Snowflake validation.
                    matches = [name for name, (_node, source) in sources[id(scope)].items()
                               if getattr(source, 'expression', None) is not None
                               and column.name in source.expression.named_selects]
                    if len(matches) != 1 or scope.can_be_correlated:
                        continue  # Leave unknown ownership unchanged, not bound to a driver.
                    binding = aliases[id(scope)][matches[0]]
                column_bindings.append((column, binding))
        if safe_alias_match:
            cte_names = {id(scope): f"_publication_cte_{index}"
                         for index, scope in enumerate(scopes)
                         if isinstance(scope.expression.parent, exp.CTE)}
            for column, binding in column_bindings:
                column.set("table", exp.to_identifier(binding))
            for scope in scopes:
                for name, (node, source) in sources[id(scope)].items():
                    # Keep alias column lists: changing those changes output binding.
                    relation = node.parent if isinstance(node.parent, exp.Subquery) else node
                    alias = relation.args.get("alias")
                    if alias is None:
                        alias = exp.TableAlias()
                        relation.set("alias", alias)
                    alias.set("this", exp.to_identifier(aliases[id(scope)][name]))
                    if isinstance(node, exp.Table) and id(source) in cte_names:
                        node.set("this", exp.to_identifier(cte_names[id(source)]))
                if id(scope) in cte_names:
                    scope.expression.parent.args["alias"].set("this", exp.to_identifier(cte_names[id(scope)]))
        # Parentheses already determine the parsed operator tree. Removing their
        # wrapper nodes preserves precedence while tolerating compiler formatting.
        for node in list(tree.find_all(exp.Paren)):
            node.replace(node.this)
        for node in tree.walk():
            node.comments = None
            if isinstance(node, exp.TryCast):
                target = node.args.get("to")
                source = node.this
                if (
                    isinstance(target, exp.DataType)
                    and target.is_type("DATE")
                    and isinstance(source, exp.Literal)
                    and source.is_string
                    and node.args.get("probe_date_format") is True
                    and node.args.get("safe") is True
                    and all(node.args.get(key) is None for key in ("format", "action", "default"))
                ):
                    # SQLGlot adds safe=True when reparsing its TRY_CAST rendering
                    # of TRY_TO_DATE applied to a date-shaped string literal.
                    node.set("safe", None)
            if isinstance(node, exp.Identifier) and node.args.get("quoted") and re.fullmatch(r"[A-Z_][A-Z0-9_$]*", node.name):
                node.set("quoted", False)
        return tree

    @staticmethod
    def _attribute_preview_binding_agrees(item: MappingSqlMappingItem) -> bool:
        name = str(item.attribute_name or "").strip().lstrip("$")
        if not name:
            return False
        constant = str(item.constant_value or "").strip()
        if not constant:
            return False
        if constant.upper() == f"${name}".upper():
            return True
        return not constant.startswith("$")

    @classmethod
    def _firm_value_script(
        cls,
        canonical_sql: str,
        graph: RelationGraphContext,
        resolved_placeholders: dict[str, str],
    ) -> str | None:
        """The extraction script engineers run: firm values SET once, used as $Name.

        Only firm values the query actually uses are declared, under the project's
        own name for each (``$TRANSACTIONFIRMID`` is written ``$TransactionFirmID``).
        Returns None when the query uses no resolved firm value.
        """
        used = sorted(
            {
                placeholder.upper()
                for placeholder in cls._placeholders_in_sql(canonical_sql)
                if placeholder.upper() in resolved_placeholders
            }
        )
        if not used:
            return None
        names: dict[str, str] = {}
        for binding in graph.value_bindings:
            placeholder = str(binding.value or "").strip()
            if cls._is_placeholder(placeholder) and placeholder.upper() in used:
                name = str(binding.attribute_name or "").strip().lstrip("$") or placeholder[1:]
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    names.setdefault(placeholder.upper(), name)
        canonical_names = {key: f"${names.get(key, key[1:])}" for key in used}
        header = [
            f"SET {canonical_names[key][1:]} = {resolved_placeholders[key]};" for key in used
        ]
        query = cls._substitute_placeholders(canonical_sql, canonical_names)
        return (
            "-- Firm values\n"
            + "\n".join(header)
            + "\n\n-- Read-only extraction query\n"
            + query.rstrip().rstrip(";")
            + ";"
        )

    def _compile_accepted_precedent(
        self,
        body: MappingSqlCompileRequest,
    ) -> MappingSqlCompileResponse:
        """Restore validated query shaping when every target accepted one exact precedent."""
        precedent_id = str(body.accepted_precedent_sttm_id or "").strip()
        if not precedent_id:
            raise ValueError("Accepted precedent mapping ID is empty.")
        if not body.mappings or any(
            str(mapping.precedent_decision or "").lower()
            not in {"accept_precedent", "reuse_precedent_candidate"}
            or str(mapping.precedent_mapping_id or "") != precedent_id
            for mapping in body.mappings
        ):
            raise ValueError(
                "Precedent query shaping requires every compiled target to accept the same precedent."
            )
        if self._settings is None:
            raise ValueError("Precedent query shaping is unavailable without metadata settings.")
        table = self._settings.qualify_table_name("TBL_STTM")
        rows = self._session.sql(
            f"""
            SELECT RAW_MAPPING_SQL, STATUS
            FROM {table}
            WHERE TO_VARCHAR(STTM_ID) = ?
              AND UPPER(COALESCE(STATUS, '')) IN ('COMPLETE', 'PUBLISHED', 'IN_PROGRESS')
              AND COALESCE(RUNTIME_SUPPRESSED, FALSE) = FALSE
            LIMIT 1
            """,
            params=[precedent_id],
        ).collect()
        if not rows:
            raise ValueError(f"Accepted precedent {precedent_id} is not available or complete.")
        row = rows[0].as_dict() if hasattr(rows[0], "as_dict") else dict(rows[0])
        status = str(row.get("STATUS") or "").upper()
        required_decision = (
            "reuse_precedent_candidate" if status == "IN_PROGRESS" else "accept_precedent"
        )
        if any(str(item.precedent_decision or "").lower() != required_decision for item in body.mappings):
            raise ValueError("Precedent decision does not match its current approval status.")
        raw_sql = str(row.get("RAW_MAPPING_SQL") or "")
        if not raw_sql.strip():
            raise ValueError(f"Accepted precedent {precedent_id} has no stored SQL.")
        if not body.accepted_precedent_sql_hash or hashlib.sha256(raw_sql.strip().encode("utf-8")).hexdigest() != body.accepted_precedent_sql_hash:
            raise ValueError("Accepted precedent SQL changed after source preparation.")
        parsed = parse_sql_document(raw_sql)
        expected_targets = {mapping.target_column.upper() for mapping in body.mappings}
        precedent_targets = {item.target_alias.upper() for item in parsed.column_mappings}
        if expected_targets != precedent_targets:
            missing = sorted(expected_targets - precedent_targets)
            extra = sorted(precedent_targets - expected_targets)
            raise ValueError(
                "Accepted precedent target contract differs from the current mapping: "
                f"missing={missing}, extra={extra}"
            )
        query_match = re.search(
            r"(?im)^WITH\s+[A-Za-z_][\w$]*\s+AS\s*\(",
            raw_sql,
        )
        if query_match is None:
            raise ValueError(f"Accepted precedent {precedent_id} has no query body.")
        preview_sql = raw_sql[query_match.start():].strip()
        if not is_single_read_only_query(preview_sql):
            raise ValueError("Accepted precedent query is not one read-only SELECT.")
        selected_sources = [
            node.table.qualified_name.upper()
            for node in body.relation_graph.nodes
            if node.kind == RelationNodeKind.PHYSICAL_TABLE and node.table is not None
        ]
        active_sources, active_ctes = active_sql_lineage(raw_sql, parsed)
        for reference in active_sources:
            normalized = reference.replace('"', '').upper()
            matches = [
                source for source in selected_sources
                if source == normalized or source.endswith(f".{normalized}")
            ]
            if len(matches) != 1:
                raise ValueError("Accepted precedent source is missing or ambiguous in the current graph.")
        query_ast = parse_one(preview_sql, read="snowflake")
        with_clause = query_ast.args.get("with_") or query_ast.args.get("with")
        if with_clause is not None:
            with_clause.set("expressions", [
                cte for cte in with_clause.expressions
                if cte.alias_or_name.upper() in active_ctes
            ])
        preview_sql = query_ast.sql(dialect="snowflake")
        resolved_placeholders = self._resolved_placeholder_sql(body.relation_graph)
        for variable in parsed.variable_bindings:
            placeholder = f"${variable.name}"
            if not variable.resolved_value or not re.search(
                rf"(?i)IDENTIFIER\s*\(\s*{re.escape(placeholder)}\s*\)", preview_sql
            ):
                continue
            reference = variable.resolved_value.replace('"', '').upper()
            matches = [
                source for source in selected_sources
                if source == reference or source.endswith(f".{reference}")
            ]
            if len(matches) != 1:
                raise ValueError("An accepted precedent table variable is outside the current source graph.")
            resolved_placeholders[placeholder] = self._compile_constant(matches[0], "VARCHAR")
        preview_sql = self._substitute_placeholders(preview_sql, resolved_placeholders)
        # Snowflake accepts IDENTIFIER('DB.SCHEMA.TABLE') in a FROM clause, but
        # the read-only preview guard deliberately requires an AST-qualified
        # physical table. Lower only exact, authorized table identifiers here;
        # leave any other dynamic identifier for the guard to reject.
        source_by_name = {source.upper(): source for source in selected_sources}
        preview_sql = re.sub(
            r"(?i)\bIDENTIFIER\s*\(\s*'([A-Za-z_][\w$]*(?:\.[A-Za-z_][\w$]*){2})'\s*\)",
            lambda match: source_by_name.get(match.group(1).upper(), match.group(0)),
            preview_sql,
        )
        preview_sql = self._qualify_precedent_physical_tables(
            preview_sql,
            body.relation_graph,
        )
        unresolved = sorted(set(re.findall(r"\$[A-Za-z_][\w$]*", preview_sql)))
        target_columns = [
            self._safe_sql_identifier(mapping.target_column, label="target column")
            for mapping in body.mappings
        ]
        generated_sql = preview_sql
        if body.target_table:
            generated_sql = (
                f"INSERT INTO {body.target_table.qualified_name} (\n  "
                + ",\n  ".join(target_columns)
                + f"\n)\n{preview_sql.rstrip(';')};"
            )
        ready = not unresolved
        warnings = [
            f"Restored complete query shaping from precedent {precedent_id}."
        ]
        if status == "IN_PROGRESS":
            warnings.append("Historical mapping is in progress; business-rule approval is required before completion.")
        if unresolved:
            warnings.append("Resolve project-specific Value placeholders before execution.")
        if body.validate_with_explain and ready:
            self._compile_preview_sql(preview_sql)
        return MappingSqlCompileResponse(
            valid=True,
            ready=ready,
            preview_sql=preview_sql,
            generated_sql=generated_sql,
            relation_aliases=dict(parsed.table_aliases),
            required_relation_ids=list(parsed.source_tables),
            unresolved_placeholders=unresolved,
            warnings=warnings,
            input_hash=body.input_hash,
        )

    @classmethod
    def _target_sql_identifier(cls, mapping):
        if not mapping.target_sql_name:
            return cls._safe_sql_identifier(mapping.target_column,label='target column')
        token = cls._safe_sql_identifier(mapping.target_sql_name,label='target column')
        identifier = parse_one(token,read='snowflake',into=exp.Identifier)
        identity = identifier.name if identifier.args.get("quoted") else identifier.name.upper()
        if mapping.target_column not in {identifier.name, identity}:
            raise ValueError('Target SQL identifier does not match target display identity')
        return token

    @staticmethod
    def _safe_sql_identifier(value: str, *, label: str) -> str:
        token = str(value or "").strip()
        valid = bool(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*', token))
        if label in {'column', 'join column', 'target column', 'relation alias'}:
            valid = valid or bool(re.fullmatch(r'"(?:[^"]|"")+"', token))
        if not valid:
            raise ValueError(f"Invalid {label}: {value}")
        return token

    @staticmethod
    def _sql_alias_key(value) -> str:
        if isinstance(value, exp.Identifier):
            return value.name if value.args.get('quoted') else value.name.upper()
        text = str(value or '')
        return text[1:-1].replace('""', '"') if text.startswith('"') and text.endswith('"') else text.upper()

    @staticmethod
    def _is_placeholder(value: str | None) -> bool:
        return bool(re.fullmatch(r"\$[A-Za-z_][A-Za-z0-9_]*", str(value or "").strip()))

    @staticmethod
    def _stored_project_value(value: Any) -> str:
        """Firm values imported from SQL can keep their quotes (SET X = 'Active')."""
        text = str(value).strip()
        if len(text) >= 2 and text[0] == text[-1] == "'":
            return text[1:-1].replace("''", "'")
        return text

    @staticmethod
    def suspicious_project_values(attributes: list[Any]) -> list[str]:
        """Names whose stored value looks like captured script text, not a value."""
        names: list[str] = []
        for attribute in attributes:
            value = str(getattr(attribute, "attribute_value", "") or "")
            if "\n" in value or "--" in value or re.search(r"(?i)';|\bSET\s+[A-Za-z_]\w*\s*=", value):
                names.append(str(getattr(attribute, "attribute_name", "") or ""))
        return sorted(name for name in names if name)

    @classmethod
    def with_project_values(
        cls,
        graph: RelationGraphContext | None,
        attributes: list[Any],
    ) -> RelationGraphContext:
        """Resolve the project's firm values into the graph's Value bindings.

        The project attributes table is the source of truth: a binding for
        ``$TransactionFirmID`` (any casing) takes the stored value and type, and
        every other project value becomes an available binding, so placeholders
        inside custom transformations resolve too.
        """
        graph = graph or RelationGraphContext()
        by_name: dict[str, Any] = {}
        for attribute in attributes:
            name = str(getattr(attribute, "attribute_name", "") or "").strip()
            if name and getattr(attribute, "attribute_value", None) is not None:
                by_name.setdefault(name.upper(), attribute)
        def resolved(binding: ValueBinding, attribute: Any) -> ValueBinding:
            return binding.model_copy(
                update={
                    "resolved_value": cls._stored_project_value(attribute.attribute_value),
                    "data_type": str(attribute.attribute_type or "").upper() or binding.data_type,
                    "attribute_name": attribute.attribute_name,
                    "is_placeholder": True,
                    "allow_project_specific_value": True,
                    "resolution_status": "project_attribute",
                }
            )

        bindings: list[ValueBinding] = []
        matched: set[str] = set()
        for binding in graph.value_bindings:
            placeholder = str(binding.value or "").strip()
            attribute = by_name.get(placeholder[1:].upper()) if cls._is_placeholder(placeholder) else None
            if attribute is not None:
                matched.add(placeholder[1:].upper())
                binding = resolved(binding, attribute)
            elif cls._is_placeholder(placeholder):
                # Removed or unavailable current-project values cannot inherit
                # another project's frontend snapshot resolution.
                binding = binding.model_copy(update={"resolved_value": None,
                    "resolution_status": "placeholder_contract", "is_placeholder": True,
                    "allow_project_specific_value": False})
            bindings.append(binding)
        existing_ids = {binding.binding_id for binding in bindings}
        for key, attribute in by_name.items():
            if key in matched:
                continue
            binding_id = f"project-{attribute.attribute_name}"
            if binding_id in existing_ids:
                continue
            bindings.append(
                resolved(
                    ValueBinding(binding_id=binding_id, value=f"${attribute.attribute_name}"),
                    attribute,
                )
            )
        return graph.model_copy(update={"value_bindings": bindings})

    @classmethod
    def _resolved_placeholder_sql(cls, graph: RelationGraphContext | None) -> dict[str, str]:
        """Resolved Value contracts as safe SQL, keyed by upper-cased placeholder.

        Project value names are unique ignoring case, so ``$TRANSACTIONFIRMID`` and
        ``$TransactionFirmID`` are the same value.
        """
        resolved: dict[str, str] = {}
        for binding in graph.value_bindings if graph is not None else []:
            placeholder = str(binding.value or "").strip()
            if not binding.is_placeholder or not cls._is_placeholder(placeholder):
                continue
            if str(binding.resolution_status or "").lower() not in {"resolved", "project_attribute"}:
                continue
            if binding.resolved_value is None:
                continue
            resolved.setdefault(
                placeholder.upper(),
                cls._compile_constant(binding.resolved_value, binding.data_type),
            )
        return resolved

    # Comments, string literals and quoted identifiers are matched first so that
    # placeholders are only replaced in SQL code, never inside text. A comment such
    # as /* Client's */ must not open a string literal. Mirrors SQL_PLACEHOLDER_SCAN
    # in frontend project-attribute-utils.ts.
    _SQL_PLACEHOLDER_SCAN = re.compile(
        r"--[^\r\n]*|/\*.*?\*/|\$\$.*?\$\$"
        r"|('(?:[^']|'')*')|(\"(?:[^\"]|\"\")*\")|(?<![A-Za-z0-9_$])(\$[A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_$])",
        re.S,
    )

    @classmethod
    def _substitute_placeholders(cls, sql: str, resolved: dict[str, str]) -> str:
        if not resolved or "$" not in sql:
            return sql

        def replace(match: re.Match[str]) -> str:
            literal, _identifier, placeholder = match.groups()
            if placeholder:
                return resolved.get(placeholder.upper(), placeholder)
            if literal:
                # '$TransactionFirmID' is the placeholder written as text; the value
                # replaces the whole literal (never ''<value>'').
                inner = literal[1:-1].strip()
                if cls._is_placeholder(inner) and inner.upper() in resolved:
                    return resolved[inner.upper()]
            return match.group(0)

        return cls._SQL_PLACEHOLDER_SCAN.sub(replace, sql)

    @classmethod
    def _placeholders_in_sql(cls, sql: str) -> set[str]:
        """Placeholders still present as SQL code or as a whole quoted literal."""
        found: set[str] = set()
        for literal, _identifier, placeholder in cls._SQL_PLACEHOLDER_SCAN.findall(sql or ""):
            if placeholder:
                found.add(placeholder)
            elif literal and cls._is_placeholder(literal[1:-1].strip()):
                found.add(literal[1:-1].strip())
        return found

    @classmethod
    def resolve_sql_placeholders(cls, sql: str, graph: RelationGraphContext | None) -> str:
        return cls._substitute_placeholders(sql, cls._resolved_placeholder_sql(graph))

    @classmethod
    def resolve_payload_sql(cls, payload: Any) -> None:
        """Resolve firm values in SQL the client sends for review/preview execution."""
        graph = getattr(payload, "relation_graph", None)
        for field in (
            "source_query_sql", "preview_sql", "generated_sql",
            "approved_preview_sql", "approved_generated_sql",
        ):
            value = getattr(payload, field, None)
            if isinstance(value, str):
                setattr(payload, field, cls.resolve_sql_placeholders(value, graph))

    @staticmethod
    def _qualify_precedent_physical_tables(
        sql: str,
        graph: RelationGraphContext,
    ) -> str:
        """Make imported query bodies independent of the compiler session schema."""
        result = sql
        physical_nodes = [
            node
            for node in graph.nodes
            if node.kind == RelationNodeKind.PHYSICAL_TABLE and node.table is not None
        ]
        for node in sorted(
            physical_nodes,
            key=lambda item: len(str(item.table.table if item.table else "")),
            reverse=True,
        ):
            assert node.table is not None
            table_name = node.table.table
            qualified = node.table.qualified_name
            result = re.sub(
                rf"(?i)(\b(?:FROM|JOIN)\s+)(?![A-Za-z0-9_$]+\.){re.escape(table_name)}(?=\s|$)",
                lambda match, replacement=qualified: match.group(1) + replacement,
                result,
            )
        return result

    @classmethod
    def _compile_constant(cls, value: str | None, target_type: str | None) -> str:
        raw = str(value) if value is not None else ''
        token = raw.strip()
        data_type = str(target_type or '').upper()
        if value is None or token.upper() == "NULL":
            return "NULL"
        if not token and re.match(r'^(NUMBER|DECIMAL|NUMERIC|INT|INTEGER|BIGINT|FLOAT|DOUBLE|BOOLEAN|BOOL|DATE|TIME)', data_type):
            return "NULL"  # Existing typed non-text blank-input contract.
        if cls._is_placeholder(token):
            return token
        data_type = str(target_type or "").upper()
        if re.match(r"^(NUMBER|DECIMAL|NUMERIC|INT|INTEGER|BIGINT|FLOAT|DOUBLE)", data_type) and re.fullmatch(r"[-+]?(?:\d+\.?\d*|\.\d+)", token):
            return token
        if re.match(r"^(BOOLEAN|BOOL)", data_type) and token.upper() in {"TRUE", "FALSE"}:
            return token.upper()
        # Snowflake interprets backslash escapes as well as doubled quotes.
        return "'" + raw.replace("\\", "\\\\").replace("'", "''") + "'"

    @staticmethod
    def _string_literal(value: str) -> str:
        """An exact Snowflake single-quoted string literal for ``value``."""
        return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"

    # String literals and quoted identifiers are matched first, so comment
    # markers inside text (for example '%/*%') are never treated as comments.
    _SQL_COMMENT_SCAN = re.compile(r"('(?:''|[^'])*')|(\"(?:\"\"|[^\"])*\")|--[^\r\n]*|/\*.*?\*/", re.S)

    @classmethod
    def _strip_sql_comments(cls, sql: str) -> str:
        return cls._SQL_COMMENT_SCAN.sub(lambda match: match.group(0) if match.group(1) or match.group(2) else " ", sql)

    @classmethod
    def _reject_query_level_expression(cls, expression: str, *, target: str) -> None:
        scrubbed = cls._SQL_COMMENT_SCAN.sub(
            lambda match: "''" if match.group(1) else match.group(0) if match.group(2) else " ", expression
        )
        if re.search(r"(?is)(?:^|[;\s])(SELECT|WITH|FROM|JOIN|WHERE|QUALIFY|GROUP\s+BY|HAVING|ORDER\s+BY)(?:\s|$)", scrubbed):
            raise ValueError(f"Query-level SQL is not allowed inside {target}.")
        if ";" in scrubbed:
            raise ValueError(f"Statement separators are not allowed inside {target}.")

    @staticmethod
    def _display_aliases(nodes: list[RelationNode]) -> dict[str, str]:
        """Readable SQL names for relations whose stored alias carries an identity digest.

        The workspace keeps ``<name>_<digest>`` aliases so stored references stay
        stable however the selection changes. The SQL a person reads names each
        relation by its table or CTE name instead (``contacts``,
        ``addresses_one_per_contacts``) when that name is unique in the graph, is
        not a reserved word and is not already used inside any relation's SQL.
        Otherwise the stored alias is kept.
        """
        stems: dict[str, str] = {}
        cte_aliases: set[str] = set()
        for node in nodes:
            alias = str(node.alias or "")
            match = re.fullmatch(r"([a-z_][a-z0-9_]*)_([0-9a-z]{6})", alias)
            if not match:
                continue
            identities = [
                node.relation_id,
                node.derived_source_id,
                node.table.qualified_name if node.table is not None else None,
            ]
            if any(
                value and _identity_digest(str(value).strip()) == match.group(2)
                for value in identities
            ):
                stems[alias] = match.group(1)
                if node.table is None:
                    cte_aliases.add(alias)
        if not stems:
            return {}
        taken: dict[str, int] = {}
        for node in nodes:
            name = stems.get(str(node.alias or ""), str(node.alias or "")).lower()
            taken[name] = taken.get(name, 0) + 1
        # Same-name physical tables get a deterministic schema-qualified label,
        # never a position-based suffix that changes when sources are reordered.
        for node in nodes:
            alias = str(node.alias or "")
            stem = stems.get(alias)
            if stem and taken.get(stem.lower(), 0) > 1 and node.table is not None:
                qualifier = re.sub(r"[^a-z0-9_]", "_", node.table.schema.lower())
                candidate = f"{stem}_{qualifier}"
                if sum(1 for other in nodes if other.table is not None
                       and other.table.table.lower() == node.table.table.lower()
                       and other.table.schema.lower() == node.table.schema.lower()) > 1:
                    database = re.sub(r"[^a-z0-9_]", "_", node.table.database.lower())
                    candidate = f"{candidate}_{database}"
                stems[alias] = candidate
        taken = {}
        for node in nodes:
            name = stems.get(str(node.alias or ""), str(node.alias or "")).lower()
            taken[name] = taken.get(name, 0) + 1
        # A CTE name shadows an unqualified table of the same name, so a readable
        # CTE name must not already appear as a word inside any relation's SQL.
        relation_sql = " ".join(str(node.sql_text or "") for node in nodes).lower()
        return {
            alias: stem
            for alias, stem in stems.items()
            if taken.get(stem.lower()) == 1
            and stem.upper() not in _SQL_RESERVED_WORDS
            and not (
                alias in cte_aliases
                and re.search(
                    rf"(?<![a-z0-9_$.]){re.escape(stem.lower())}(?![a-z0-9_$])", relation_sql
                )
            )
        }

    @classmethod
    def _with_display_aliases(cls, sql: str, renames: dict[str, str]) -> str:
        """Rename only bound outer-query aliases, preserving exact source text elsewhere."""
        if not renames or not sql:
            return sql
        from sqlglot.optimizer.scope import traverse_scope

        tree = parse_one(sql, read="snowflake")
        scopes = list(traverse_scope(tree))
        if not scopes:
            return sql
        root = scopes[-1]
        lookup = {alias.upper(): stem for alias, stem in renames.items()}
        occupied = {name.upper() for scope in scopes for name in scope.sources}
        # Conservative across nested scopes: a new name must not capture any
        # existing qualifier or unqualified table/CTE reference.
        occupied.update(table.name.upper() for table in tree.find_all(exp.Table)
                        if not table.db and not table.catalog)
        edits: dict[tuple[int, int], str] = {}

        def add(identifier, replacement):
            if not isinstance(identifier, exp.Identifier) or identifier.args.get("quoted"):
                raise ValueError("Cannot safely rename quoted generated alias")
            start, end = identifier.meta.get("start"), identifier.meta.get("end")
            if start is None or end is None:
                raise ValueError("Missing source positions for generated alias")
            edits[(start, end + 1)] = replacement

        for name, (table, source) in root.selected_sources.items():
            replacement = lookup.get(name.upper())
            if not replacement or replacement.upper() in occupied:
                continue
            if not isinstance(table, exp.Table):
                continue
            pending = dict(edits)
            try:
                alias = table.args.get("alias")
                if alias:
                    add(alias.this, replacement)
                elif not table.db and not table.catalog:
                    # Generated CTE: rename its outer definition and bound use.
                    cte = next((item for item in tree.ctes if item.alias == table.name), None)
                    if cte is None:
                        continue
                    # Nested references to the CTE need a broader resolver.
                    if any(other is not table and other.name == table.name and not other.db
                           for other in tree.find_all(exp.Table)):
                        continue
                    add(cte.args["alias"].this, replacement)
                    add(table.this, replacement)
                else:
                    continue
                for scope in scopes:
                    for column in scope.columns:
                        if column.table.upper() != name.upper() or column.db or column.catalog:
                            continue
                        owner = scope
                        while owner is not None and not any(
                            key.upper() == column.table.upper() for key in owner.sources
                        ):
                            owner = owner.parent
                        if owner is root:
                            add(column.args.get("table"), replacement)
            except ValueError:
                edits = pending
        for (start, end), replacement in sorted(edits.items(), reverse=True):
            sql = sql[:start] + replacement + sql[end:]
        return sql

    @staticmethod
    def _render_imported_ctes(sql: str, nodes: list[RelationNode], aliases: dict[str, str]) -> str:
        """Keep durable bindings stable; render original names in the output AST."""
        imported = [node for node in nodes if node.original_cte_name and node.relation_id.startswith("sql-cte:")]
        if not imported:
            return sql
        from sqlglot.optimizer.scope import traverse_scope
        query = parse_one(sql, read="snowflake")
        root = list(traverse_scope(query))[-1]
        outer_ctes = query.args.get("with_")
        if not outer_ctes:
            return sql
        occupied = {table.alias_or_name.upper() for table in root.tables}
        occupied.update(cte.alias_or_name.upper() for cte in outer_ctes.expressions)
        for node in imported:
            current = aliases[node.relation_id]
            outer = next((cte for cte in outer_ctes.expressions if cte.alias_or_name == current), None)
            if outer is None:
                continue
            body = outer.this
            inner_with = body.args.get("with_")
            from_clause = body.args.get("from_")
            if not isinstance(body, exp.Select) or not inner_with or not from_clause or not isinstance(from_clause.this, exp.Table):
                continue
            if from_clause.this.db or from_clause.this.catalog or from_clause.this.args.get('alias'):
                continue
            # Only unwrap the exact standalone CTE envelope generated at upload.
            if len(body.expressions) != 1 or not isinstance(body.expressions[0], exp.Star) or any(body.expressions[0].args.values()):
                continue
            if any(value for key, value in body.args.items() if key not in {"expressions", "from_", "with_"}):
                continue
            inner = next((cte for cte in inner_with.expressions if cte.alias_or_name == from_clause.this.name), None)
            if inner is None or inner.args["alias"].args.get("columns") or inner_with.args.get("recursive"):
                continue
            original = inner.args["alias"].this.copy()
            if original.sql(dialect="snowflake") != node.original_cte_name:
                continue
            definition = inner.this.copy()
            dependencies = [cte.copy() for cte in inner_with.expressions if cte is not inner]
            # Lexical dependencies and nested WITHs must never be flattened together.
            if dependencies and definition.args.get("with_"):
                continue
            if dependencies:
                # Only a parser-captured original definition authorizes restoring
                # its lexical WITH siblings. Generic self-contained CTEs stay nested.
                original_definition = parse_one(node.definition_sql, read='snowflake') if node.definition_sql else None
                hoist = bool(node.query_scope and original_definition == definition)
                dep_keys = {MappingSqlService._sql_alias_key(cte.args['alias'].this) for cte in dependencies}
                if hoist:
                    for scope in traverse_scope(query):
                        for table in scope.tables:
                            if (not table.db and not table.catalog
                                    and MappingSqlService._sql_alias_key(table.this) in dep_keys
                                    and isinstance(scope.sources.get(table.alias_or_name), exp.Table)):
                                hoist = False  # A new outer CTE could capture a physical name.
                current_definitions = {MappingSqlService._sql_alias_key(cte.args['alias'].this): cte for cte in outer_ctes.expressions}
                if hoist and any(key in current_definitions and current_definitions[key].this != cte.this
                                 for cte in dependencies
                                 for key in [MappingSqlService._sql_alias_key(cte.args['alias'].this)]):
                    hoist = False
                if hoist:
                    position = outer_ctes.expressions.index(outer)
                    additions = [cte for cte in dependencies
                                 if MappingSqlService._sql_alias_key(cte.args['alias'].this) not in current_definitions]
                    outer_ctes.set('expressions', [*outer_ctes.expressions[:position], *additions, *outer_ctes.expressions[position:]])
                else:
                    definition.set("with_", exp.With(expressions=dependencies))
            outer.set("this", definition)
            candidate = original.name.upper()
            # An unqualified physical table in any sibling/nested scope can be
            # captured by a new outer CTE name. Keep the stable alias in that case.
            if any(table.name.upper() == candidate and not table.db and not table.catalog
                   for table in query.find_all(exp.Table)):
                continue
            if candidate in occupied and candidate != current.upper():
                # Collision: keep the stable internal alias, not an ambiguous name.
                continue
            if not original.args.get("quoted") and candidate in _SQL_RESERVED_WORDS:
                continue
            # Resolve before renaming: textual matches in another scope are not
            # sufficient evidence that a reference points at this CTE.
            bound_references = []
            for scope in traverse_scope(query):
                for alias, (table, source) in scope.selected_sources.items():
                    if isinstance(table, exp.Table) and getattr(source, 'expression', None) is outer.this:
                        bound_references.append((scope, alias, table))
            outer.args["alias"].set("this", original.copy())
            for scope, alias, table in bound_references:
                table.set('this', original.copy())
                if not table.args.get('alias'):
                    for column in scope.columns:
                        if column.table == alias:
                            column.set('table', original.copy())
            occupied.add(candidate)
        return query.sql(dialect="snowflake", pretty=True)

    @staticmethod
    def _alias_stem(token: str) -> str:
        """Strip a positional or identity-generated alias suffix."""
        text = str(token or "").strip().lower()
        stem, separator, suffix = text.rpartition("_")
        if separator and stem and re.fullmatch(r"\d+|[0-9a-z]{6}", suffix):
            return stem
        return text

    @staticmethod
    def _resolve_legacy_alias_relation(
        qualifier: str,
        nodes: dict[str, RelationNode],
        alias_to_id: dict[str, str],
    ) -> str | None:
        """Resolve a stored alias from a superseded generation scheme."""
        candidates: dict[str, set[str]] = {}

        def register(key: str | None, relation_id: str) -> None:
            token = str(key or "").strip().lower()
            if token:
                candidates.setdefault(token, set()).add(relation_id)

        for relation_id, node in nodes.items():
            alias = next(
                (
                    candidate_alias
                    for candidate_alias, candidate_id in alias_to_id.items()
                    if candidate_id == relation_id
                ),
                None,
            )
            if alias is None or str(node.alias).startswith('"'):
                continue
            register(alias, relation_id)
            register(MappingSqlService._alias_stem(alias or ""), relation_id)
            if node.table and node.table.table:
                register(node.table.table, relation_id)
            if node.physical_view_name:
                register(node.physical_view_name.rsplit(".", 1)[-1], relation_id)
            register(relation_id.rsplit(".", 1)[-1], relation_id)
            if node.kind in {RelationNodeKind.CTE, RelationNodeKind.DERIVED_SOURCE}:
                for identity in (node.derived_source_id, node.relation_id):
                    if identity and identity.startswith("sql-cte:"):
                        display_name = identity.removeprefix("sql-cte:")
                        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", display_name):
                            register(display_name, relation_id)

        for key in (qualifier, MappingSqlService._alias_stem(qualifier)):
            matches = candidates.get(str(key or "").strip().lower(), set())
            if len(matches) == 1:
                return next(iter(matches))
            if matches:
                return None
        return None

    @staticmethod
    def _resolve_dependency_relation(
        dependency: str,
        nodes: dict[str, RelationNode],
        alias_to_id: dict[str, str],
        *,
        nodes_by_upper_id: dict[str, str] | None = None,
    ) -> str | None:
        token = str(dependency).strip()
        if token in nodes:
            return token
        # Imported CTE parents may be embedded in a selected node's complete SQL,
        # not separate FROM relations. Retain that owner rather than exposing the
        # parent as a new source (which would bypass its population filters).
        owners = []
        for relation_id, node in nodes.items():
            if token not in node.parent_relation_ids or not node.sql_text:
                continue
            if not token.startswith("sql-cte:"):
                continue
            name = token.rsplit(":", 1)[-1]
            try:
                tree = parse_one(node.sql_text, read="snowflake")
                ctes = list(tree.find_all(exp.CTE))
                matches = [cte for cte in ctes if cte.alias == name]
                if len(matches) != 1:
                    continue
                from sqlglot.optimizer.scope import Scope, build_scope
                from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
                match_index = ctes.index(matches[0])
                tree = normalize_identifiers(tree, dialect="snowflake")
                expected = list(tree.find_all(exp.CTE))[match_index].this
                root_scope = build_scope(tree)
                pending = [root_scope] if root_scope else []
                visited = set()
                while pending:
                    scope = pending.pop()
                    if id(scope) in visited:
                        continue
                    visited.add(id(scope))
                    if scope.expression is expected:
                        owners.append(relation_id)
                        break
                    pending.extend(source for _, source in scope.selected_sources.values()
                                   if isinstance(source, Scope))
            except (ParseError, TokenError, ValueError):
                continue
        if owners:
            return owners[0] if len(owners) == 1 else None
        qualifier, separator, _ = token.rpartition(".")
        if token.lower().startswith(('sql-cte:', 'sql-cte-instance:', 'sql-instance:')):
            return qualifier if separator and qualifier in nodes else None
        try:
            reference = parse_one(token, read="snowflake")
            if isinstance(reference, exp.Column) and len(reference.parts) >= 2:
                qualifier = reference.args['table'].sql(dialect='snowflake') if len(reference.parts) == 2 else ".".join(
                    part.sql(dialect="snowflake") for part in reference.parts[:-1])
                separator = "."
        except (ParseError, TokenError, ValueError):
            pass  # Exact opaque graph IDs retain the existing guarded lookup.
        if not separator:
            return None
        if MappingSqlService._sql_alias_key(qualifier) in alias_to_id:
            return alias_to_id[MappingSqlService._sql_alias_key(qualifier)]
        if qualifier in nodes:
            return qualifier
        qualifier_upper = qualifier.upper()
        resolved_node_id = (nodes_by_upper_id or {}).get(qualifier_upper)
        if resolved_node_id is not None:
            return resolved_node_id
        physical_matches = [relation_id for relation_id, node in nodes.items()
                            if node.table and node.table.qualified_name.upper() == qualifier_upper]
        if physical_matches:
            return physical_matches[0] if len(physical_matches) == 1 else None
        for relation_id, node in nodes.items():
            if node.physical_view_name and node.physical_view_name.upper() == qualifier_upper:
                return relation_id
        return MappingSqlService._resolve_legacy_alias_relation(
            qualifier, nodes, alias_to_id
        )

    @staticmethod
    def _normalize_expression_namespace(
        expression: str,
        nodes: dict[str, RelationNode],
        aliases: dict[str, str],
    ) -> str:
        normalized = expression
        replacements: list[tuple[str, str]] = []
        short_form_owners: dict[str, set[str]] = {}

        def collect_short_forms(name: str | None, relation_id: str) -> None:
            parts = [part for part in str(name or "").split(".") if part]
            if len(parts) < 2:
                return
            for candidate in (parts[-1], ".".join(parts[-2:])):
                short_form_owners.setdefault(candidate.upper(), set()).add(relation_id)

        for relation_id, node in nodes.items():
            alias = aliases[relation_id]
            replacements.append((relation_id, alias))
            if node.table:
                # A physical name shared by query instances cannot choose one.
                if sum(other.table == node.table for other in nodes.values()) == 1:
                    replacements.append((node.table.qualified_name, alias))
                collect_short_forms(node.table.qualified_name, relation_id)
            if node.physical_view_name:
                replacements.append((node.physical_view_name, alias))
                collect_short_forms(node.physical_view_name, relation_id)

        # Only unique short forms are safe. Ambiguous table names deliberately
        # remain unresolved and are rejected by alias validation.
        reserved = {alias.upper() for alias in aliases.values()}
        reserved.update(source.upper() for source, _ in replacements)
        for candidate, owners in short_form_owners.items():
            if len(owners) != 1 or candidate in reserved:
                continue
            replacements.append((candidate, aliases[next(iter(owners))]))

        for source, alias in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
            # Namespace substitution must not alter rule literals or comments.
            flags = '' if source in nodes and source != (nodes[source].table.qualified_name if nodes[source].table else None) else '(?i)'
            pattern = rf"{flags}(?<![A-Za-z0-9_$]){re.escape(source)}\."
            chunks = re.split(r"('(?:''|[^'])*'|--[^\r\n]*|/\*[\s\S]*?\*/|\$\$[\s\S]*?\$\$)", normalized)
            normalized = ''.join(chunk if index % 2 else re.sub(pattern, f"{alias}.", chunk)
                                 for index, chunk in enumerate(chunks))
        return normalized

    @staticmethod
    def _normalize_legacy_expression_aliases(
        expression: str,
        nodes: dict[str, RelationNode],
        alias_to_id: dict[str, str],
        aliases: dict[str, str],
    ) -> str:
        """Rewrite superseded alias qualifiers onto their current aliases."""
        tree = parse_one(expression, read="snowflake")
        known = set(alias_to_id)
        known.update(node.relation_id.upper() for node in nodes.values())
        changed = False
        for column in tree.find_all(exp.Column):
            qualifier = column.table
            identifier = column.args.get("table")
            if not qualifier or column.db or column.catalog or identifier.args.get("quoted"):
                continue
            if qualifier.upper() in known:
                continue
            relation_id = MappingSqlService._resolve_legacy_alias_relation(
                qualifier, nodes, alias_to_id
            )
            if relation_id is None:
                continue
            alias = aliases[relation_id]
            column.set("table", exp.to_identifier(alias[1:-1].replace('""','"'), quoted=True)
                       if alias.startswith('"') else exp.to_identifier(alias))
            changed = True
        return tree.sql(dialect="snowflake") if changed else expression

    @staticmethod
    def _bind_physical_column_case(
        expression: str,
        nodes: dict[str, RelationNode],
        alias_to_id: dict[str, str],
        *,
        outer_query: bool = False,
    ) -> str:
        """Bind metadata spelling; never rewrite quoted picks or nested CTE SQL."""
        tree = parse_one(expression, read="snowflake")
        if outer_query:
            from sqlglot.optimizer.scope import traverse_scope
            scopes = list(traverse_scope(tree))
            columns = scopes[-1].columns if scopes else []
        else:
            columns = list(tree.find_all(exp.Column))
        changed = False
        for column in columns:
            if column.this.args.get("quoted") or column.db or column.catalog:
                continue
            relation_id = alias_to_id.get(MappingSqlService._sql_alias_key(column.args.get("table")))
            node = nodes.get(relation_id)
            if node is None or node.kind != RelationNodeKind.PHYSICAL_TABLE:
                continue
            names = set()
            for output in node.output_columns:
                if not isinstance(output, dict):
                    continue
                name = str(output.get("name") or output.get("column_name") or "").strip()
                if name.startswith('"') and name.endswith('"'):
                    name = name[1:-1].replace('""', '"')
                if name:
                    names.add(name)
            # Snowflake's unquoted uppercase identity takes precedence when it
            # exists alongside a separately quoted mixed-case column.
            if column.name.upper() in names:
                continue
            matches = [name for name in names if name.upper() == column.name.upper()]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous source column case: {column.sql(dialect='snowflake')}")
            if len(matches) == 1:
                column.set("this", exp.to_identifier(matches[0], quoted=True))
                changed = True
        return tree.sql(dialect="snowflake", pretty=outer_query) if changed else expression

    @staticmethod
    def _validate_expression_aliases(
        expression: str,
        alias_to_id: dict[str, str],
        nodes: dict[str, RelationNode],
    ) -> None:
        tree = parse_one(expression, read="snowflake")
        known = set(alias_to_id)
        known.update(node.relation_id.upper() for node in nodes.values())
        qualified_columns = [column for column in tree.find_all(exp.Column) if column.table]
        for column in qualified_columns:
            qualifier = column.table
            qualifier_identifier = column.args.get("table")
            if (column.db or column.catalog or MappingSqlService._sql_alias_key(qualifier_identifier) not in known):
                raise ValueError(f"Undefined SQL alias in mapping expression: {qualifier}")
        for column in qualified_columns:
            relation_id = alias_to_id.get(MappingSqlService._sql_alias_key(column.args.get("table")))
            if relation_id is None:
                continue
            node = nodes[relation_id]
            available = MappingSqlService._relation_output_columns(node)
            passthrough_base = None if available else MappingSqlService._passthrough_base(node, nodes)
            # A `SELECT * FROM <table>` CTE exposes exactly its table's columns.
            source = nodes[passthrough_base] if passthrough_base else node
            if passthrough_base:
                available = MappingSqlService._relation_output_columns(source)
            if not available:
                if node.kind in {RelationNodeKind.DERIVED_SOURCE, RelationNodeKind.CTE} and not passthrough_base:
                    raise ValueError(
                        f"Derived relation {node.relation_id} has no validated output-column contract."
                    )
                continue
            quoted = bool(column.this.args.get("quoted"))
            exact_names = {
                str(item.get("name") or item.get("column_name") or "").strip().strip('"')
                for item in source.output_columns if isinstance(item, dict)
            }
            if not exact_names and source.sql_text:
                statement = parse_one(source.sql_text, read="snowflake")
                select = statement if isinstance(statement, exp.Select) else statement.find(exp.Select)
                exact_names = {item.alias_or_name for item in select.expressions} if select else set()
            if (column.name not in exact_names if quoted else column.name.upper() not in available):
                raise UnknownRelationColumnError(column.name, node.relation_id, available)

        # Bare function labels parse as columns. Check unqualified references
        # when every relation supplies an output contract.
        available_by_node = [MappingSqlService._relation_output_columns(node) for node in nodes.values()]
        for column in tree.find_all(exp.Column):
            if not column.table and column.name and all(available_by_node):
                owners = sum(column.name.upper() in available for available in available_by_node)
                if not owners:
                    raise ValueError(f"Undefined column in mapping expression: {column.name}")
                if owners > 1:
                    raise ValueError(f"Ambiguous column in mapping expression: {column.name}; qualify the selected source alias.")

    @staticmethod
    def _relation_output_columns(node: RelationNode) -> set[str]:
        declared = {
            str(item.get("name") or item.get("column_name") or "").strip().upper()
            for item in node.output_columns
            if isinstance(item, dict)
            and str(item.get("name") or item.get("column_name") or "").strip()
        }
        if declared:
            return declared
        if not node.sql_text:
            return set()
        try:
            statement = parse_one(node.sql_text, read="snowflake")
        except Exception:
            return set()
        select = statement if isinstance(statement, exp.Select) else statement.find(exp.Select)
        if select is None:
            return set()
        return {
            str(item.alias_or_name or "").strip().upper()
            for item in select.expressions
            if not isinstance(item, exp.Star) and str(item.alias_or_name or "").strip()
        }

    @staticmethod
    def _normalize_join_type(value: str) -> str:
        token = " ".join(str(value or "INNER").upper().split())
        allowed = {"INNER", "LEFT", "LEFT OUTER", "RIGHT", "RIGHT OUTER", "FULL", "FULL OUTER"}
        if token not in allowed:
            raise ValueError(f"Unsupported join type: {value}")
        return token

    @staticmethod
    def _reverse_join_type(value: str) -> str:
        """Preserve outer-join semantics when traversal attaches the left endpoint."""
        return {
            "LEFT": "RIGHT",
            "LEFT OUTER": "RIGHT OUTER",
            "RIGHT": "LEFT",
            "RIGHT OUTER": "LEFT OUTER",
        }.get(value, value)

    @staticmethod
    def _connected_join_plan(driving_id: str, required_ids: set[str], edges: list[Any]) -> tuple[set[str], list[Any]]:
        connected = {driving_id}
        ordered: list[Any] = []
        pending = list(edges)
        progressed = True
        while progressed and required_ids - connected:
            progressed = False
            for edge in list(pending):
                left_in = edge.left_relation_id in connected
                right_in = edge.right_relation_id in connected
                if left_in == right_in:
                    continue
                ordered.append(edge)
                connected.add(edge.right_relation_id if left_in else edge.left_relation_id)
                pending.remove(edge)
                progressed = True
        return connected, ordered

    @staticmethod
    def _passthrough_base(node: RelationNode, nodes: dict[str, RelationNode]) -> str | None:
        """The one physical relation a derived `SELECT * FROM <table>` returns unchanged.

        Every SELECT in the SQL must be a bare `*` with no filter, join, DISTINCT,
        grouping or limit, so the CTE has the table's exact columns and rows.
        """
        from app.core.cte_bindings import identifier_key

        if node.definition_relation_id:
            # A second occurrence (USER_MASTER mu, USER_MASTER createuser) shares one definition.
            definition = nodes.get(node.definition_relation_id)
            if definition is None or definition.definition_relation_id:
                return None
            return MappingSqlService._passthrough_base(definition, nodes)
        if node.kind == RelationNodeKind.PHYSICAL_TABLE or not node.sql_text or len(node.base_relation_ids) != 1:
            return None
        base = nodes.get(node.base_relation_ids[0])
        if base is None or base.kind != RelationNodeKind.PHYSICAL_TABLE or base.table is None:
            return None
        try:
            statements = parse(node.sql_text, read="snowflake")
            base_key = tuple(identifier_key(part) for part in parse_one(base.table.qualified_name, read="snowflake").parts)
        except (ParseError, TokenError):
            return None
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            return None
        tree = statements[0]
        if any(tree.find_all(exp.Union, exp.Intersect, exp.Except)) or any(
            with_clause.args.get("recursive") for with_clause in tree.find_all(exp.With)
        ):
            return None
        for select in tree.find_all(exp.Select):
            star = select.expressions[0] if len(select.expressions) == 1 else None
            if not isinstance(star, exp.Star) or any(star.args.values()):
                return None
            if any(value for key, value in select.args.items() if key not in {"expressions", "from_", "with_"}):
                return None
        physical = [table for table in tree.find_all(exp.Table) if table.catalog and table.db]
        if len(physical) != 1 or tuple(identifier_key(part) for part in physical[0].parts) != base_key:
            return None
        return base.relation_id

    @staticmethod
    def _compile_driver(body, nodes) -> str | None:
        driver = body.driving_relation_id if body.driving_relation_id in nodes else None
        if driver is None:
            driver = next((key for key, node in nodes.items() if node.table and key == node.table.qualified_name
                           and '"' not in key and key.upper() == str(body.driving_relation_id).upper()), None)
        return driver

    @classmethod
    def _bind_unjoined_passthrough_bases(cls, body, nodes):
        """Read an unjoined physical table through the one joined `SELECT *` CTE over it.

        An uploaded script joins its lookup CTE (USER_MASTER mu), while the table
        the CTE wraps is also selected. A mapping bound to that unjoined table has
        no join of its own; the joined pass-through returns the same columns and
        rows. Executable copies only; persisted rules and graph remain unchanged.
        """
        from app.core.cte_bindings import identifier_key

        driver = cls._compile_driver(body, nodes)
        if driver is None:
            return body, []
        connected, _ = cls._connected_join_plan(driver, set(nodes), body.relation_graph.edges)
        wrappers: dict[str, list[str]] = {}
        for relation_id in sorted(connected):
            base = cls._passthrough_base(nodes[relation_id], nodes)
            if base and base not in connected:
                wrappers.setdefault(base, []).append(relation_id)
        # Two joined pass-throughs of one table (owner, creator) are distinct roles.
        targets = {base: ids[0] for base, ids in wrappers.items() if len(ids) == 1}
        if not targets:
            return body, []
        qualifier_keys: dict[str, list[tuple[str, ...]]] = {}
        for relation_id, node in nodes.items():
            names = [node.alias, *([node.table.qualified_name] if node.table else [])]
            keys = []
            for name in names:
                try:
                    keys.append(tuple(identifier_key(part) for part in parse_one(name, read="snowflake").parts))
                except (ParseError, TokenError):
                    continue
            qualifier_keys[relation_id] = keys
        notes = []

        def adapt(text, target):
            if not text:
                return text
            try:
                tree = parse_one(text, read="snowflake")
            except (ParseError, TokenError):
                return text
            if any(tree.find_all(exp.Select)):
                return text
            changed = False
            for column in list(tree.find_all(exp.Column)):
                qualifier = tuple(identifier_key(part) for part in column.parts[:-1])
                if not qualifier:
                    continue
                owners = {relation_id for relation_id, keys in qualifier_keys.items()
                          if any(len(qualifier) <= len(key) and key[-len(qualifier):] == qualifier for key in keys)}
                if len(owners) != 1 or next(iter(owners)) not in targets:
                    continue
                base = next(iter(owners))
                wrapper = nodes[targets[base]]
                replacement = parse_one(f"{wrapper.alias}.{column.this.sql(dialect='snowflake')}", read="snowflake")
                notes.append(
                    f"Target {target}: executable binding {column.sql(dialect='snowflake')} -> "
                    f"{replacement.sql(dialect='snowflake')} ({nodes[base].table.qualified_name} is not joined; "
                    "read through its joined SELECT * CTE; authored rule unchanged)."
                )
                if column is tree:
                    tree = replacement
                else:
                    column.replace(replacement)
                changed = True
            return tree.sql(dialect="snowflake") if changed else text

        mappings = []
        for mapping in body.mappings:
            if mapping.mapping_mode != "source":
                mappings.append(mapping)
                continue
            mappings.append(mapping.model_copy(update={
                "expression": adapt(mapping.expression, mapping.target_column),
                "source_column": adapt(mapping.source_column, mapping.target_column),
                "source_columns": [adapt(value, mapping.target_column) for value in mapping.source_columns],
                "source_dependencies": [adapt(value, mapping.target_column) for value in mapping.source_dependencies],
            }))
        return body.model_copy(update={"mappings": mappings}), list(dict.fromkeys(notes))

    @classmethod
    def _bind_connected_cte_outputs(cls, body, nodes, alias_to_id):
        """Adapt executable copies only; persisted rules and graph remain unchanged."""
        from app.core.cte_bindings import direct_output_bindings, identifier_key

        driver = cls._compile_driver(body, nodes)
        if driver is None or nodes[driver].kind != RelationNodeKind.DERIVED_SOURCE:
            return body, []
        connected, _ = cls._connected_join_plan(driver, set(nodes), body.relation_graph.edges)
        # A passthrough on a nullable lookup side is not equivalent to the driver.
        # Restrict implicit adaptation to the driver's proven output columns.
        output_map = direct_output_bindings(nodes[driver].sql_text or '', nodes[driver].output_columns)
        notes = []

        def adapt(text, target):
            if not text:
                return text
            try:
                tree = parse_one(text, read='snowflake')
            except (ParseError, TokenError):
                return text
            if any(tree.find_all(exp.Select)):
                return text
            changed = False
            for column in tree.find_all(exp.Column):
                qualifier = tuple(identifier_key(part) for part in column.parts[:-1])
                candidates = []
                for relation_id, node in nodes.items():
                    names = [node.alias]
                    if node.table:
                        names.append(node.table.qualified_name)
                    keys = [tuple(identifier_key(part) for part in parse_one(name, read='snowflake').parts) for name in names]
                    if qualifier and any(len(qualifier) <= len(key) and key[-len(qualifier):] == qualifier for key in keys):
                        candidates.append(relation_id)
                if len(candidates) != 1:
                    continue
                relation_id = candidates[0]
                node = nodes[relation_id]
                if relation_id in connected or node.table is None:
                    continue
                table = parse_one(node.table.qualified_name, read='snowflake')
                physical = tuple(identifier_key(part) for part in table.parts) + (identifier_key(column.this),)
                choices = output_map.get(physical, [])
                if len(choices) != 1:
                    continue
                replacement = parse_one(f'{nodes[driver].alias}.{choices[0]}', read='snowflake')
                notes.append(f'Target {target}: executable binding {column.sql(dialect="snowflake")} -> {replacement.sql(dialect="snowflake")} (proven direct CTE output; authored rule unchanged).')
                if column is tree:
                    tree = replacement
                else:
                    column.replace(replacement)
                changed = True
            return tree.sql(dialect='snowflake') if changed else text

        mappings = []
        for mapping in body.mappings:
            if mapping.mapping_mode != 'source':
                mappings.append(mapping)
                continue
            mappings.append(mapping.model_copy(update={
                'expression': adapt(mapping.expression, mapping.target_column),
                'source_column': adapt(mapping.source_column, mapping.target_column),
                'source_columns': [adapt(value, mapping.target_column) for value in mapping.source_columns],
                'source_dependencies': [adapt(value, mapping.target_column) for value in mapping.source_dependencies],
            }))
        return body.model_copy(update={'mappings': mappings}), list(dict.fromkeys(notes))

    @staticmethod
    def _expression_relation_ids(expression: str, alias_to_id: dict[str, str]) -> set[str]:
        """Return relations referenced by qualified columns in an expression."""
        found: set[str] = set()
        for column in parse_one(expression, read="snowflake").find_all(exp.Column):
            relation_id = alias_to_id.get(MappingSqlService._sql_alias_key(column.args.get("table")))
            if relation_id is not None:
                found.add(relation_id)
        return found

    @staticmethod
    def _derived_source_aliases(node: RelationNode) -> dict[str, str]:
        """Resolve aliases in derived SQL back to qualified physical tables."""
        if not node.sql_text:
            return {}
        try:
            statement = parse_one(node.sql_text, read="snowflake")
        except Exception:
            return {}
        aliases: dict[str, str] = {}
        for table in statement.find_all(exp.Table):
            qualified = ".".join(
                part for part in (table.catalog, table.db, table.name) if part
            ).upper()
            alias = str(table.alias_or_name or "").strip().upper()
            if alias and qualified:
                aliases[alias] = qualified
        return aliases

    @classmethod
    def _derived_output_column_for_parent(
        cls,
        node: RelationNode,
        base_id: str,
        parent_column: str,
    ) -> str | None:
        """Find the derived output carrying one physical parent's join column."""
        target = str(parent_column or "").strip().upper()
        if not target:
            return None
        available = cls._relation_output_columns(node)
        base_upper = base_id.upper()
        base_short = base_upper.rsplit(".", 1)[-1]
        lineage = [
            item
            for item in node.column_semantics
            if isinstance(item, dict) and item.get("source_columns")
        ]
        if lineage:
            alias_map = cls._derived_source_aliases(node)

            def qualifier_is_base(qualifier: str) -> bool:
                resolved = alias_map.get(qualifier)
                if resolved is not None:
                    return (
                        resolved == base_upper
                        or resolved.rsplit(".", 1)[-1] == base_short
                    )
                return qualifier in {base_upper, base_short}

            matches: set[str] = set()
            for item in lineage:
                name = str(item.get("name") or "").strip().upper()
                if not name or name not in available:
                    continue
                for source in item.get("source_columns") or []:
                    text = str(source or "").strip().upper()
                    qualifier, separator, column = text.rpartition(".")
                    if separator:
                        if column == target and qualifier_is_base(qualifier):
                            matches.add(name)
                    elif text == target and len(node.base_relation_ids) == 1:
                        matches.add(name)
            return next(iter(matches)) if len(matches) == 1 else None
        if len(node.base_relation_ids) == 1 and target in available:
            return target
        return None

    @classmethod
    def _lineage_inherited_edges(
        cls,
        *,
        disconnected_ids: set[str],
        nodes: dict[str, RelationNode],
        edges: list[Any],
        connected_ids: set[str],
        existing_edge_ids: set[str],
    ) -> list[RelationEdge]:
        """Re-project a validated parent join onto a disconnected derived source."""
        inherited: list[RelationEdge] = []
        for relation_id in sorted(disconnected_ids):
            node = nodes.get(relation_id)
            if node is None or node.kind != RelationNodeKind.DERIVED_SOURCE:
                continue
            if not cls._relation_output_columns(node):
                continue
            for base_id in node.base_relation_ids:
                if base_id == relation_id or base_id not in nodes:
                    continue
                for edge in edges:
                    if edge.left_relation_id == base_id:
                        other_id, base_on_left = edge.right_relation_id, True
                    elif edge.right_relation_id == base_id:
                        other_id, base_on_left = edge.left_relation_id, False
                    else:
                        continue
                    if other_id == relation_id or other_id not in connected_ids:
                        continue
                    if not edge.conditions:
                        continue
                    rewritten: list[RelationshipConditionItem] = []
                    for condition in edge.conditions:
                        parent_column = (
                            condition.left_column
                            if base_on_left
                            else condition.right_column
                        )
                        derived_column = cls._derived_output_column_for_parent(
                            node, base_id, parent_column
                        )
                        if derived_column is None:
                            rewritten = []
                            break
                        rewritten.append(
                            RelationshipConditionItem(
                                left_column=(
                                    derived_column
                                    if base_on_left
                                    else condition.left_column
                                ),
                                operator=condition.operator,
                                right_column=(
                                    condition.right_column
                                    if base_on_left
                                    else derived_column
                                ),
                                connector=condition.connector,
                            )
                        )
                    if not rewritten:
                        continue
                    base_side = "left" if base_on_left else "right"
                    filters: list[RelationshipLiteralFilter] = []
                    for literal_filter in edge.literal_filters:
                        if literal_filter.side != base_side:
                            filters.append(literal_filter)
                            continue
                        derived_column = cls._derived_output_column_for_parent(node, base_id, literal_filter.column)
                        if derived_column is None:
                            # Without its discriminator the join would be wrong.
                            filters = []
                            rewritten = []
                            break
                        filters.append(literal_filter.model_copy(update={"column": derived_column}))
                    if not rewritten:
                        continue
                    edge_id = f"lineage:{relation_id}:{edge.edge_id}"
                    if edge_id in existing_edge_ids:
                        continue
                    existing_edge_ids.add(edge_id)
                    inherited.append(
                        RelationEdge(
                            edge_id=edge_id,
                            left_relation_id=(relation_id if base_on_left else other_id),
                            right_relation_id=(other_id if base_on_left else relation_id),
                            join_type=edge.join_type,
                            conditions=rewritten,
                            additional_predicate=edge.additional_predicate,
                            literal_filters=filters,
                            provenance="DERIVED_LINEAGE",
                            validation_status=edge.validation_status,
                        )
                    )
        return inherited

    @staticmethod
    def _ordered_cte_nodes(nodes: list[RelationNode], required_ids: set[str]) -> list[RelationNode]:
        derived_nodes = {
            node.relation_id: node for node in nodes
            if node.kind in {RelationNodeKind.DERIVED_SOURCE, RelationNodeKind.CTE}
        }
        needed_ids = {node_id for node_id in required_ids if node_id in derived_nodes}

        def include_parents(node_id: str) -> None:
            node = derived_nodes.get(node_id)
            if node is None:
                return
            for parent_id in node.parent_relation_ids:
                if parent_id in derived_nodes and parent_id not in needed_ids:
                    needed_ids.add(parent_id)
                    include_parents(parent_id)

        for node_id in list(needed_ids):
            include_parents(node_id)
        needed = {node_id: derived_nodes[node_id] for node_id in needed_ids}
        ordered: list[RelationNode] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node_id: str) -> None:
            if node_id in visited:
                return
            if node_id in visiting:
                raise ValueError(f"Circular derived-source dependency involving {node_id}.")
            visiting.add(node_id)
            node = needed[node_id]
            for parent_id in node.parent_relation_ids:
                if parent_id in needed:
                    visit(parent_id)
            visiting.remove(node_id)
            visited.add(node_id)
            ordered.append(node)

        for node_id in needed:
            visit(node_id)
        return ordered

    @staticmethod
    def _bind_source_placeholder(expression: str, dependencies: list[str]) -> str:
        """Bind a bare ``source`` token (rule-template shorthand) to the one mapped column.

        Agents write rules such as ``CAST(source AS VARCHAR)``. Left as-is the
        token is an undefined identifier at run time. Only an unqualified word
        outside string literals is replaced, and only when exactly one column
        is mapped, so the binding is unambiguous.
        """
        if len(dependencies) != 1:
            return expression
        column = dependencies[0]
        parts = re.split(r"('(?:''|[^'])*')", expression)
        return "".join(
            part if index % 2 else _SOURCE_PLACEHOLDER_RE.sub(column, part)
            for index, part in enumerate(parts)
        )

    @staticmethod
    def _relation_sql(node: RelationNode, aliases: dict[str, str], self_contained: bool,
                      definition: RelationNode | None = None) -> str:
        alias = aliases[node.relation_id]
        if node.kind == RelationNodeKind.PHYSICAL_TABLE:
            if not node.table:
                raise ValueError(f"Physical relation {node.relation_id} has no table reference.")
            return f"{node.table.qualified_name} AS {alias}"
        source = definition or node
        if source.physical_view_name and (not self_contained or not source.sql_text):
            return f"{source.physical_view_name} AS {alias}"
        if source.relation_id != node.relation_id:
            return f"{aliases[source.relation_id]} AS {alias}"
        return alias

    def parse(self, body: MappingSqlParseRequest, *, project_values: dict[str, str] | None = None) -> MappingSqlParseResponse:
        canonical_sql = body.sql
        if project_values is not None:
            statements = [statement for statement in parse(body.sql, read="snowflake") if statement is not None]
            if not statements or not isinstance(statements[-1], exp.Query):
                raise ValueError("Edit one extraction SELECT query, optionally preceded by current-project SET declarations.")
            for statement in statements[:-1]:
                if not isinstance(statement, exp.Set):
                    raise ValueError("Only current-project SET declarations may precede the extraction query.")
                for item in statement.expressions:
                    assignment = item.this
                    if not isinstance(assignment, exp.EQ):
                        raise ValueError("Use one named firm value per SET declaration.")
                    name = "$" + assignment.this.name.lstrip("$").upper()
                    expected = project_values.get(name)
                    if expected is None or assignment.expression.sql(dialect="snowflake") != parse_one(expected, read="snowflake").sql(dialect="snowflake"):
                        raise ValueError("SET declarations must match this project's firm values. Change firm values in Project Settings, then compile again.")
            canonical_sql = statements[-1].sql(dialect="snowflake")
            unresolved = {name for name in self._placeholders_in_sql(canonical_sql) if name.upper() not in project_values}
            if unresolved:
                raise ValueError("Add the missing firm values in Project Settings: " + ", ".join(sorted(unresolved)))
            body = body.model_copy(update={"sql": canonical_sql})
        parsed = parse_sql_document(body.sql)
        known = {table.qualified_name.upper(): table for table in body.known_tables}
        cte_names = {item.name.upper() for item in parsed.ctes}
        unresolved: list[str] = []
        ambiguous: dict[str, list[str]] = {}

        def resolve(name: str | None) -> str | None:
            if not name:
                return None
            upper = name.upper()
            if upper in cte_names:
                return name
            if upper in known:
                return known[upper].qualified_name
            candidates = [fqn for fqn in known if fqn == upper or fqn.endswith(f".{upper}")]
            if len(candidates) == 1:
                return known[candidates[0]].qualified_name
            if len(candidates) > 1:
                ambiguous[name] = sorted(candidates)
            elif name.count(".") < 2:
                unresolved.append(name)
            return name

        source_tables = [resolve(name) or name for name in parsed.source_tables]
        target_table = resolve(parsed.target_table)
        if target_table is None:
            current_target = body.current_workspace.get("target_table")
            if isinstance(current_target, str) and current_target.strip():
                target_table = current_target
        joins = []
        for item in parsed.join_patterns:
            join = item.to_dict()
            join["left_table"] = resolve(item.left_table) or item.left_table
            join["right_table"] = resolve(item.right_table) or item.right_table
            joins.append(join)
        mapping_rows = []
        for mapping in parsed.column_mappings:
            item = mapping.to_dict()
            source_table = None
            if mapping.source_table:
                source_table = parsed.table_aliases.get(mapping.source_table.upper())
                source_table = source_table or resolve(mapping.source_table)
            item["source_table"] = source_table
            item["target_column"] = mapping.target_alias or mapping.source_column
            resolved_columns: list[str] = []
            for source_column in mapping.source_columns:
                qualifier, separator, column_name = source_column.rpartition(".")
                if separator:
                    resolved_table = parsed.table_aliases.get(qualifier.upper())
                    resolved_table = resolved_table or resolve(qualifier)
                    resolved_columns.append(
                        ".".join(part for part in (resolved_table, column_name) if part)
                    )
                else:
                    resolved_columns.append(source_column)
            if not resolved_columns and mapping.mapping_mode == "source" and mapping.source_column:
                resolved_columns = [
                    ".".join(
                        part
                        for part in (item.get("source_table"), mapping.source_column)
                        if part
                    )
                ]
            item["source_columns"] = resolved_columns
            mapping_mode = mapping.mapping_mode
            constant_value = mapping.constant_value
            attribute_name = None
            if isinstance(constant_value, str):
                variable_match = re.fullmatch(
                    r"\$([A-Za-z_][A-Za-z0-9_]*)",
                    constant_value.strip(),
                )
                if variable_match:
                    candidate_name = variable_match.group(1)
                    resolved_value = parsed.variables.get(candidate_name.upper())
                    if project_values is not None and f"${candidate_name.upper()}" in project_values:
                        mapping_mode = "attribute"
                        attribute_name = candidate_name
                        constant_value = f"${candidate_name}"
                    elif resolved_value is not None:
                        mapping_mode = "attribute"
                        attribute_name = candidate_name
                        constant_value = resolved_value
            item["mapping_mode"] = mapping_mode
            item["constant_value"] = constant_value
            item["attribute_name"] = attribute_name
            item["expression"] = mapping.transformation
            item["rule"] = (
                "Value"
                if mapping_mode in {"constant", "attribute"}
                else ("Custom" if mapping.transformation else "Direct")
            )
            item["status"] = "MAPPED"
            mapping_rows.append(item)
        filters = [
            rule.to_dict()
            for rule in parsed.business_rules
            if rule.rule_type in {"where_filter", "qualify_filter", "grouping", "sorting"}
        ]
        parsed_document = parsed.to_dict()
        from app.core.query_scope_contract import bind_existing_cte_definitions
        bind_existing_cte_definitions(parsed_document, body.current_workspace.get("derived_sources") or [], canonical_sql)
        workspace = {
            "parsed_document": parsed_document,
            "source_tables": source_tables,
            "target_table": target_table,
            "mapping_rows": mapping_rows,
            "relationships": joins,
            "filters": filters,
            "ctes": parsed_document.get("ctes") or [],
            "derived_sources": [
                item for item in parsed_document.get("ctes") or [] if item.get("is_derived_source")
            ],
            "business_rules": [item.to_dict() for item in parsed.business_rules],
            "transformations": parsed.transformations,
            "sql": body.sql,
        }
        diff = self._workspace_diff(body.current_workspace, workspace)
        warnings = list(parsed.parse_warnings)
        if ambiguous:
            warnings.append("Resolve ambiguous table references before applying SQL changes.")
        if unresolved:
            warnings.append("Resolve unqualified table references before applying SQL changes.")
        return MappingSqlParseResponse(
            valid=not ambiguous and not unresolved and bool(source_tables or target_table),
            canonical_sql=canonical_sql,
            preview_sql=self._substitute_placeholders(canonical_sql, project_values or {}),
            parsed_workspace=workspace,
            diff=diff,
            warnings=warnings,
            unresolved_references=sorted(set(unresolved)),
            ambiguous_references=ambiguous,
        )

    @staticmethod
    def _workspace_diff(
        current: dict[str, Any],
        parsed: dict[str, Any],
    ) -> dict[str, list[Any]]:
        diff: dict[str, list[Any]] = {}
        for key in ("source_tables", "mapping_rows", "relationships", "filters", "ctes"):
            before = current.get(key) if isinstance(current.get(key), list) else []
            after = parsed.get(key) if isinstance(parsed.get(key), list) else []
            before_tokens = {json.dumps(item, sort_keys=True, default=str) for item in before}
            after_tokens = {json.dumps(item, sort_keys=True, default=str) for item in after}
            diff[f"{key}_added"] = [json.loads(item) for item in sorted(after_tokens - before_tokens)]
            diff[f"{key}_removed"] = [json.loads(item) for item in sorted(before_tokens - after_tokens)]
        if current.get("target_table") != parsed.get("target_table"):
            diff["target_table_changed"] = [
                {"before": current.get("target_table"), "after": parsed.get("target_table")}
            ]
        return diff

    def preview(self, body: MappingSqlPreviewRequest) -> MappingSqlPreviewResponse:
        preview_sql = self._normalize_sql(body.approved_preview_sql or body.preview_sql)
        generated_sql = self._normalize_sql(body.approved_generated_sql or body.generated_sql)
        if not preview_sql:
            raise ValueError("Preview SQL is empty.")
        if self._is_placeholder_sql(preview_sql) or self._is_placeholder_sql(generated_sql):
            raise ValueError("Map at least one target attribute before previewing results.")

        if body.mappings:
            if body.relation_graph is None:
                raise ValueError("Preview mappings require their current source graph.")
            for item in body.mappings:
                if item.mapping_mode == "constant" and item.constant_value is None:
                    raise ValueError("Preview contains a missing constant value.")
                if item.mapping_mode == "attribute" and not self._attribute_preview_binding_agrees(item):
                    raise ValueError("Preview Project Value name and placeholder disagree.")
            checked = self.compile(MappingSqlCompileRequest(
                relation_graph=body.relation_graph,
                mappings=[item.model_copy(update={"status": "MAPPED"}) for item in body.mappings],
                target_table=body.target_table,
                driving_relation_id=body.driving_relation_id,
                where_predicates=body.where_predicates,
                group_by_expressions=body.group_by_expressions,
                order_by_expressions=body.order_by_expressions,
                validate_with_explain=True,
            ))
            if not checked.valid or not checked.ready or checked.unresolved_placeholders:
                raise ValueError("Preview contains mappings that are not executable.")
            preview_tree = parse_one(preview_sql, read="snowflake")
            aliases = [self._sql_alias_key(item.args.get("alias") or item.this)
                       for item in preview_tree.selects if isinstance(item, (exp.Alias, exp.Column))]
            expected = [self._sql_alias_key(self._target_sql_identifier(item)) for item in body.mappings]
            if len(aliases) != len(expected) or set(aliases) != set(expected):
                raise ValueError("Preview SQL must include every submitted mapping exactly once.")
        transformed = self._execute_preview_sql(preview_sql, limit=body.preview_limit)
        source_aliases = self._build_source_alias_map(body.mappings)
        warnings: list[str] = []
        if source_aliases:
            try:
                source_rows = self._execute_source_value_preview(
                    preview_sql,
                    source_aliases,
                    limit=body.preview_limit,
                    graph=body.relation_graph,
                )
            except Exception as exc:
                warnings.append(
                    "Preview rows were generated, but the source-value comparison query could not be prepared. "
                    f"Reason: {self._summarize_sql_error(exc)}"
                )
                source_rows = _QueryExecutionResult(columns=[], rows=[])
        else:
            source_rows = _QueryExecutionResult(columns=[], rows=[])

        return MappingSqlPreviewResponse(
            validation_receipt={"sql_hash": hashlib.sha256(preview_sql.encode()).hexdigest(), "validation_kind": "executed_preview", "validated": True},
            valid=True,
            variant_used=body.chosen_variant,
            executed_preview_sql=preview_sql,
            executed_generated_sql=generated_sql,
            preview_columns=transformed.columns,
            preview_rows=transformed.rows,
            source_sample_aliases=source_aliases,
            source_sample_rows=source_rows.rows,
            semantic_view_name=body.semantic_view_name,
            warnings=warnings,
        )

    def _validate_preview_sql(self, sql_text: str) -> bool:
        self._compile_preview_sql(sql_text)
        return True

    def probe_preview(self, preview_sql: str, *, limit: int) -> None:
        """Run a compiled SELECT with a row limit and discard the rows.

        Used to find which column rules fail on real values; raises
        Snowflake's error unchanged.
        """
        self._execute_preview_sql(preview_sql, limit=limit)

    def _compile_preview_sql(self, sql_text: str) -> None:
        normalized = self._normalize_sql(sql_text)
        if not normalized:
            raise ValueError("Preview SQL is empty.")
        self._assert_read_only_query(normalized)
        self._session.sql(f"EXPLAIN USING TEXT {normalized}").collect()

    def _candidate_sql_is_valid(self, sql_text: str) -> bool:
        try:
            self._validate_preview_sql(sql_text)
        except Exception:
            return False
        return True

    def _execute_preview_sql(self, sql_text: str, *, limit: int) -> _QueryExecutionResult:
        normalized_sql = self._normalize_sql(sql_text)
        if self._placeholders_in_sql(normalized_sql):
            raise ValueError("Resolve project Values before executing preview SQL.")
        self._compile_preview_sql(normalized_sql)
        preview_query = (
            "SELECT * FROM (\n"
            f"{normalized_sql}\n"
            f") AS MAPPING_PREVIEW LIMIT {limit}"
        )
        dataframe = self._session.sql(preview_query)
        rows = dataframe.collect()
        return self._serialize_preview_result(dataframe.schema.fields, rows)

    @staticmethod
    def _serialize_preview_result(fields, rows) -> _QueryExecutionResult:
        # Snowpark schema names use SQL quoting; Row.as_dict keys are output names.
        # Remove exactly one SQL quoting layer and retain case, dots and embedded quotes.
        columns = []
        for field in fields:
            sql_name = field.name
            key = sql_name[1:-1].replace('""', '"') if sql_name.startswith('"') and sql_name.endswith('"') else sql_name
            columns.append(MappingSqlPreviewColumn(name=key, key=key, sql_name=sql_name,
                                                   data_type=str(field.datatype)))
        keys = [column.key for column in columns]
        if len(set(keys)) != len(keys):
            raise ValueError('Preview output names are ambiguous; use unique column aliases.')
        serialized = []
        for row in rows:
            values = row.as_dict(recursive=True)
            if any(key not in values for key in keys):
                raise ValueError('Preview output schema does not match the returned row keys.')
            serialized.append(MappingSqlPreviewRow(values=json.loads(json.dumps(values, default=str))))
        return _QueryExecutionResult(columns=columns, rows=serialized)

    @staticmethod
    def _assert_read_only_query(sql_text: str) -> None:
        try:
            statements = parse(sql_text, read="snowflake")
        except Exception as exc:
            raise ValueError(f"SQL syntax validation failed: {exc}") from exc
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            raise ValueError("Only one SELECT or WITH query may be validated or previewed.")
        forbidden = (
            exp.Insert,
            exp.Update,
            exp.Delete,
            exp.Merge,
            exp.Create,
            exp.Alter,
            exp.Drop,
            exp.Command,
        )
        if any(isinstance(node, forbidden) for node in statements[0].walk()):
            raise ValueError("DDL, DML, CALL, and command SQL are not allowed in preview.")

    def _execute_source_value_preview(
        self,
        source_query_sql: str,
        alias_map: dict[str, str],
        *,
        limit: int,
        graph: RelationGraphContext | None = None,
    ) -> _QueryExecutionResult:
        if not alias_map:
            return _QueryExecutionResult(columns=[], rows=[])
        if not source_query_sql.strip():
            return _QueryExecutionResult(columns=[], rows=[])
        preview_query = self._source_value_preview_query(
            source_query_sql, alias_map, limit=limit, graph=graph,
        )
        self._assert_read_only_query(preview_query)
        dataframe = self._session.sql(preview_query)
        rows = dataframe.collect()
        return self._serialize_preview_result(dataframe.schema.fields, rows)

    @classmethod
    def _source_value_preview_query(
        cls, source_query_sql: str, alias_map: dict[str, str], *, limit: int,
        graph: RelationGraphContext | None = None,
    ) -> str:
        # Replacing the outer projection keeps CTEs and their aliases in scope;
        # wrapping WITH ... SELECT * hides them from source column references.
        normalized = cls._normalize_sql(source_query_sql)
        if re.match(r"(?i)^FROM\b", normalized):
            normalized = "SELECT * " + normalized
        cls._assert_read_only_query(normalized)
        query = parse_one(normalized, read="snowflake")
        if not isinstance(query, exp.Select):
            raise ValueError("Source comparison requires a single SELECT projection.")
        nodes = {node.relation_id: node for node in (graph.nodes if graph else [])}
        aliases = {relation_id: node.alias for relation_id, node in nodes.items()}
        alias_to_id = {cls._sql_alias_key(alias): relation_id for relation_id, alias in aliases.items()}
        from sqlglot.optimizer.scope import traverse_scope
        scope = list(traverse_scope(query))[-1]
        outer = scope.selected_sources
        expressions = []
        for source_expr, sample_alias in alias_map.items():
            expression = cls._normalize_expression_namespace(source_expr, nodes, aliases)
            expression = cls._normalize_legacy_expression_aliases(expression, nodes, alias_to_id, aliases)
            tree = parse_one(expression, read="snowflake")
            for column in tree.find_all(exp.Column):
                qualifier = column.table
                if not qualifier:
                    continue
                # Prefer an exact current scope binding; otherwise bind a graph alias
                # through its original CTE or physical identity, never a guessed stem.
                key = cls._sql_alias_key(column.args['table'])
                def scope_identifier(table):
                    alias = table.args.get('alias')
                    return alias.this if alias is not None else table.this
                direct = [name for name, (table, _) in outer.items() if cls._sql_alias_key(scope_identifier(table)) == key]
                if len(direct) == 1:
                    continue
                owner = next((node for node in nodes.values() if cls._sql_alias_key(node.alias) == key), None)
                matches = []
                if owner is not None:
                    for name, (table, _) in outer.items():
                        if not isinstance(table, exp.Table):
                            continue
                        if owner.original_cte_name and cls._sql_alias_key(table.this) == cls._sql_alias_key(owner.original_cte_name):
                            matches.append(name)
                        elif owner.table and cls._physical_dependencies('SELECT 1 FROM ' + table.sql(dialect='snowflake')) == cls._physical_dependencies('SELECT 1 FROM ' + owner.table.qualified_name):
                            matches.append(name)
                if len(set(matches)) != 1:
                    raise ValueError(f'Source comparison cannot resolve {qualifier} in the approved query scope.')
                column.set('table', scope_identifier(outer[matches[0]][0]).copy())
                column.set('db', None)
                column.set('catalog', None)
            expressions.append(exp.alias_(tree, sample_alias))
        query.set("expressions", expressions)
        return query.limit(limit).sql(dialect="snowflake")

    @staticmethod
    def _build_source_alias_map(mappings: list[MappingSqlMappingItem]) -> dict[str, str]:
        aliases: dict[str, str] = {}
        counter = 1
        for mapping in mappings:
            source_columns = mapping.source_columns or []
            if not source_columns and mapping.source_column:
                source_columns = [
                    part.strip()
                    for part in mapping.source_column.split(",")
                    if part.strip()
                ]
            for source_expr in source_columns:
                if source_expr in aliases:
                    continue
                aliases[source_expr] = f"SRC_{counter}"
                counter += 1
        return aliases

    @staticmethod
    def _covers_target_aliases(sql_text: str, mappings: list[MappingSqlMappingItem]) -> bool:
        upper_sql = sql_text.upper()
        expected_aliases = [
            mapping.target_column.upper()
            for mapping in mappings
            if (mapping.status or "").upper() == "MAPPED"
        ]
        return all(
            f" AS {alias}" in upper_sql or re.search(rf"\b{re.escape(alias)}\b", upper_sql)
            for alias in expected_aliases
        )

    @staticmethod
    def _rebuild_insert_sql(generated_sql: str, preview_sql: str) -> str:
        generated = [statement for statement in parse(generated_sql, read="snowflake") if statement is not None]
        preview = [statement for statement in parse(preview_sql, read="snowflake") if statement is not None]
        if len(preview) != 1 or not isinstance(preview[0], exp.Query):
            raise ValueError("The corrected preview must contain a single query.")
        if len(generated) != 1 or not isinstance(generated[0], (exp.Insert, exp.Query)):
            raise ValueError("Expected one generated INSERT or query.")
        tree = generated[0]
        if isinstance(tree, exp.Query):
            return preview[0].sql(dialect="snowflake") + ";"
        if not isinstance(tree.expression, exp.Query):
            raise ValueError("Expected a query-backed INSERT.")
        tree.set("with_", None)
        tree.set("expression", preview[0])
        return tree.sql(dialect="snowflake") + ";"

    @staticmethod
    def _normalize_sql(sql_text: str | None) -> str:
        return (sql_text or "").strip().rstrip(";")

    @staticmethod
    def _is_placeholder_sql(sql_text: str) -> bool:
        normalized = sql_text.strip()
        return any(normalized.startswith(message) for message in _PLACEHOLDER_MESSAGES)

    @staticmethod
    def _normalize_source_foundation_sql(sql_text: str) -> str:
        normalized = MappingSqlService._normalize_sql(sql_text)
        stripped = re.sub(r"^\s*SELECT\s+\*\s+", "", normalized, count=1, flags=re.IGNORECASE)
        if stripped != normalized:
            return stripped.lstrip()
        return f"FROM (\n{normalized}\n) AS SOURCE_FOUNDATION"

    @staticmethod
    def _summarize_sql_error(exc: Exception) -> str:
        text = str(exc).strip()
        if not text:
            return "Snowflake returned an unknown validation error."
        collapsed = re.sub(r"\s+", " ", text)
        return collapsed[:600]

    @staticmethod
    def _build_repair_options(
        *,
        validation_error: str | None,
        has_suggested_sql: bool,
    ) -> list[dict[str, str]]:
        """Turn validation failures into safe UI actions without inventing SQL."""
        if not validation_error:
            return []

        options: list[dict[str, str]] = []
        if has_suggested_sql:
            options.append(
                {
                    "code": "apply_suggested_sql",
                    "title": "Review the suggested SQL repair",
                    "description": (
                        "Compare the validated repair with the current SQL, then explicitly apply it."
                    ),
                    "action": "review_suggested_sql",
                }
            )
        elif (
            "syntax error" in validation_error.lower()
            or "unexpected" in validation_error.lower()
        ):
            options.append(
                {
                    "code": "fix_with_ai",
                    "title": "Fix syntax with AI",
                    "description": (
                        "Ask the SQL analyst to repair only the failing syntax, then validate the "
                        "candidate in Snowflake before showing it for approval."
                    ),
                    "action": "request_ai_repair",
                }
            )

        variable_match = re.search(
            r"SESSION\s+VARIABLE\s+['\"]?(\$?[A-Z0-9_]+)",
            validation_error,
            flags=re.IGNORECASE,
        )
        if variable_match:
            identifier = variable_match.group(1)
            if not identifier.startswith("$"):
                identifier = f"${identifier}"
            options.append(
                {
                    "code": "resolve_value_binding",
                    "title": f"Resolve the Value binding {identifier}",
                    "description": (
                        "Snowflake is treating this placeholder as a session variable. Open the "
                        "mapping row and bind the project-specific Value (or configure the session "
                        "variable used for validation), then validate again."
                    ),
                    "action": "open_mapping",
                    "identifier": identifier,
                }
            )

        identifier_match = re.search(
            r"(?:INVALID\s+IDENTIFIER|IDENTIFIER)\s+['\"]([^'\"]+)['\"]",
            validation_error,
            flags=re.IGNORECASE,
        )
        if identifier_match:
            identifier = identifier_match.group(1)
            options.append(
                {
                    "code": "verify_source_contract",
                    "title": f"Verify source output {identifier}",
                    "description": (
                        "Confirm that the selected physical or derived source exposes this column "
                        "and that its relation alias is joined into the current graph. Update the "
                        "source contract or mapping dependency, then validate again."
                    ),
                    "action": "open_mapping",
                    "identifier": identifier,
                }
            )

        options.append(
            {
                "code": "edit_sql",
                "title": "Edit and re-parse the generated SQL",
                "description": (
                    "Use Edit SQL to make a reviewed correction. The workspace parser will show "
                    "the mapping, relationship, filter, and derived-source changes before applying them."
                ),
                "action": "edit_sql",
            }
        )
        return options

    def _attempt_cortex_sql_repair(
        self,
        body: MappingSqlReviewRequest,
        preview_sql: str,
        *,
        validation_error: str,
    ) -> tuple[str | None, str]:
        """Request a syntax-only repair and fail closed unless Snowflake validates it."""
        model = (
            self._settings.fir_upload_explanation_model
            if self._settings is not None
            else "claude-haiku-4-5"
        )
        target_aliases = [
            mapping.target_column
            for mapping in body.mappings
            if (mapping.status or "").upper() == "MAPPED"
        ]
        prompt = (
            "Repair the Snowflake SQL syntax below. Preserve every SELECT alias, table, join, "
            "filter, and business expression. Do not invent columns or change business logic. "
            "Return JSON only as {\"sql\":\"...\",\"summary\":\"...\"}.\n"
            f"Required target aliases: {json.dumps(target_aliases)}\n"
            f"Snowflake error: {validation_error}\nSQL:\n{preview_sql}"
        )
        try:
            raw = complete_text(
                self._session,
                model=model,
                prompt=prompt,
            )
            parsed = self._parse_json_object(raw)
            candidate = self._normalize_sql(str(parsed.get("sql") or ""))
            if not candidate or not self._covers_target_aliases(candidate, body.mappings):
                return None, "AI did not return a contract-preserving SQL repair."
            summary = str(parsed.get("summary") or "AI prepared a syntax repair for review.")
            return candidate, summary
        except CortexCompletionUnavailable as exc:
            logger.warning("Cortex SQL repair unavailable: %s", exc)
            return None, "AI could not prepare a safe SQL repair."
        except Exception as exc:
            logger.warning("Cortex SQL repair failed: %s", exc)
            return None, "AI could not prepare a safe SQL repair."

    @staticmethod
    def _parse_json_object(value: object) -> dict[str, object]:
        if isinstance(value, dict):
            for key in ("response", "content", "message"):
                nested = value.get(key)
                if nested is not None:
                    parsed = MappingSqlService._parse_json_object(nested)
                    if parsed:
                        return parsed
            return value
        if isinstance(value, list):
            for item in value:
                parsed = MappingSqlService._parse_json_object(item)
                if parsed:
                    return parsed
            return {}
        text = str(value or "").strip()
        fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
        if fenced:
            text = fenced.group(1)
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
        try:
            parsed = json.loads(text)
        except (TypeError, json.JSONDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _is_unhelpful_review_summary(text: str) -> bool:
        normalized = text.strip().lower()
        return normalized.startswith("i'm sorry") or "this question is asking for" in normalized

    def _build_review_prompt(
        self,
        body: MappingSqlReviewRequest,
        preview_sql: str,
        *,
        validation_error: str | None = None,
    ) -> str:
        source_tables = ", ".join(table.qualified_name for table in body.source_tables) or "None"
        target_table = body.target_table.qualified_name if body.target_table else "None"
        relationship_lines = [
            (
                f"- {item.left_table.qualified_name} {item.join_type} {item.right_table.qualified_name}"
                f" on {', '.join(f'{condition.left_column} {condition.operator} {condition.right_column}' for condition in item.conditions)}"
            )
            for item in body.relationships
            if item.conditions
        ]
        relation_lines: list[str] = []
        derived_sql_sections: list[str] = []
        if body.relation_graph is not None:
            for node in body.relation_graph.nodes:
                output_names = [
                    str(item.get("name") or item.get("column_name") or "").strip()
                    for item in node.output_columns
                    if isinstance(item, dict)
                    and str(item.get("name") or item.get("column_name") or "").strip()
                ]
                relation_lines.append(
                    f"- id={node.relation_id}; alias={node.alias}; kind={node.kind.value}; "
                    f"outputs={output_names or ['<contract missing>']}"
                )
                if node.kind in {RelationNodeKind.DERIVED_SOURCE, RelationNodeKind.CTE} and node.sql_text:
                    derived_sql_sections.extend(
                        [
                            f"Saved SQL for derived relation {node.relation_id} (read-only evidence):",
                            self._normalize_sql(node.sql_text)[:12000],
                        ]
                    )
        mapping_lines = []
        for mapping in body.mappings:
            if (mapping.status or "").upper() != "MAPPED":
                continue
            source_columns = mapping.source_columns or []
            if not source_columns and mapping.source_column:
                source_columns = [part.strip() for part in mapping.source_column.split(",") if part.strip()]
            mapping_lines.append(
                f"- {mapping.target_column}: sources={source_columns or ['<none>']}, "
                f"mode={mapping.mapping_mode}, "
                f"constant={mapping.constant_value if mapping.mapping_mode == 'constant' else '<none>'}, "
                f"rule={mapping.rule or 'Direct'}, expression={mapping.expression or '<none>'}"
            )

        prompt_lines = [
            "Generate the best Snowflake SELECT statement for this STTM mapping request using the semantic view.",
            f"Target table: {target_table}",
            f"Source tables: {source_tables}",
            "Required target aliases and mapping intent:",
            *(mapping_lines or ["- None"]),
            "Current relationships:",
            *(relationship_lines or ["- None"]),
            "Unified relation graph and validated output contracts:",
            *(relation_lines or ["- None"]),
            *derived_sql_sections,
            "Baseline SELECT SQL to improve or repair if needed:",
            preview_sql,
            "",
            *(
                [
                    "Snowflake validation issue that must be fixed:",
                    validation_error,
                    "",
                ]
                if validation_error
                else []
            ),
            "Instructions:",
            "1. Return a Snowflake SELECT statement only.",
            "2. Use the baseline SQL as guidance, but regenerate it in the best valid form for Snowflake if it is invalid or suboptimal.",
            "3. Preserve the target aliases exactly as written in the baseline SQL.",
            "4. Respect the listed relationships and source tables; do not introduce unrelated tables.",
            "5. Fix aggregation, grouping, casting, join, or expression issues if required.",
            "6. Never reference a derived column that is absent from that relation's output contract.",
            "7. If a required business field cannot be produced from the current graph, do not invent a column; explain that no safe repair is possible.",
            "8. Do not return INSERT statements, explanations inside the SQL, markdown fences, or DDL.",
            "9. Preserve every current-project $placeholder exactly; do not replace it with a literal or remove its business rule.",
        ]
        return "\n".join(prompt_lines)

    def _attempt_sql_repair(
        self,
        preview_sql: str,
        *,
        validation_error: str,
    ) -> tuple[str | None, str]:
        if self._needs_group_by_repair(preview_sql, validation_error):
            repaired = self._repair_missing_group_by(preview_sql)
            if repaired and self._normalize_sql(repaired) != self._normalize_sql(preview_sql):
                return (
                    repaired,
                    "Snowflake validation found aggregate expressions mixed with non-aggregated selected columns. A repaired SQL version was prepared by grouping the non-aggregated columns so you can review and apply it.",
                )
        return None, "Snowflake validation found an issue, but no safe automatic repair could be prepared."

    @staticmethod
    def _needs_group_by_repair(sql_text: str, validation_error: str) -> bool:
        upper_error = validation_error.upper()
        upper_sql = sql_text.upper()
        return (
            "GROUP BY" not in upper_sql
            and ("IS NOT A VALID GROUP BY EXPRESSION" in upper_error or "NOT AN AGGREGATE" in upper_error)
            and any(func in upper_sql for func in ("MAX(", "MIN(", "SUM(", "AVG(", "COUNT(", "LISTAGG(", "ARRAY_AGG(", "OBJECT_AGG("))
        )

    def _repair_missing_group_by(self, sql_text: str) -> str | None:
        normalized = self._normalize_sql(sql_text)
        parsed = self._parse_select_from_query(normalized)
        if not parsed:
            return None
        select_clause, remainder = parsed
        select_items = self._split_top_level(select_clause)
        if not select_items:
            return None

        non_aggregate_expressions: list[str] = []
        for item in select_items:
            expr = self._strip_alias(item)
            if self._contains_aggregate(expr):
                continue
            non_aggregate_expressions.append(expr)

        if not non_aggregate_expressions:
            return None

        upper_remainder = remainder.upper()
        insert_at = len(remainder)
        for keyword in (" QUALIFY ", " ORDER BY ", " LIMIT "):
            index = upper_remainder.find(keyword)
            if index != -1:
                insert_at = min(insert_at, index)
        before_tail = remainder[:insert_at].rstrip()
        tail = remainder[insert_at:].lstrip()
        group_by_clause = "GROUP BY\n  " + ",\n  ".join(non_aggregate_expressions)
        select_list = ",\n  ".join(select_items)
        rebuilt = f"SELECT\n  {select_list}\n{before_tail}\n{group_by_clause}"
        if tail:
            rebuilt = f"{rebuilt}\n{tail}"
        return rebuilt

    @staticmethod
    def _parse_select_from_query(sql_text: str) -> tuple[str, str] | None:
        upper_sql = sql_text.upper()
        if not upper_sql.startswith("SELECT"):
            return None
        depth = 0
        in_single = False
        in_double = False
        from_index = -1
        for index, char in enumerate(sql_text):
            previous = sql_text[index - 1] if index > 0 else ""
            if char == "'" and not in_double and previous != "\\":
                in_single = not in_single
                continue
            if char == '"' and not in_single and previous != "\\":
                in_double = not in_double
                continue
            if in_single or in_double:
                continue
            if char == "(":
                depth += 1
                continue
            if char == ")" and depth > 0:
                depth -= 1
                continue
            if depth == 0 and upper_sql[index : index + 6] == "FROM  ":
                # no-op safeguard, retained for symmetry with boundary check below
                continue
            if depth == 0 and upper_sql[index : index + 4] == "FROM":
                before = upper_sql[index - 1] if index > 0 else " "
                after = upper_sql[index + 4] if index + 4 < len(upper_sql) else " "
                if before.isspace() and after.isspace():
                    from_index = index
                    break
        if from_index == -1:
            return None
        select_clause = sql_text[6:from_index].strip()
        remainder = sql_text[from_index:].strip()
        return select_clause, remainder

    def _split_top_level(self, value: str) -> list[str]:
        parts: list[str] = []
        current: list[str] = []
        depth = 0
        in_single = False
        in_double = False
        for index, char in enumerate(value):
            previous = value[index - 1] if index > 0 else ""
            if char == "'" and not in_double and previous != "\\":
                in_single = not in_single
                current.append(char)
                continue
            if char == '"' and not in_single and previous != "\\":
                in_double = not in_double
                current.append(char)
                continue
            if not in_single and not in_double:
                if char == "(":
                    depth += 1
                elif char == ")" and depth > 0:
                    depth -= 1
                elif char == "," and depth == 0:
                    token = "".join(current).strip()
                    if token:
                        parts.append(token)
                    current = []
                    continue
            current.append(char)
        token = "".join(current).strip()
        if token:
            parts.append(token)
        return parts

    @staticmethod
    def _strip_alias(item: str) -> str:
        match = re.match(r"^(.*?)(?:\s+AS\s+|\s+)([A-Za-z_][A-Za-z0-9_$]*)\s*$", item, flags=re.IGNORECASE)
        if not match:
            return item.strip()
        expression = match.group(1).strip()
        if not expression:
            return item.strip()
        return expression

    @staticmethod
    def _contains_aggregate(expression: str) -> bool:
        upper_expression = expression.upper()
        return any(func in upper_expression for func in ("MAX(", "MIN(", "SUM(", "AVG(", "COUNT(", "LISTAGG(", "ARRAY_AGG(", "OBJECT_AGG("))

    @classmethod
    def _without_unused_optional_joins(
        cls, driving_id: str, required_ids: set[str], ordered_edges: list[Any],
    ) -> list[Any]:
        """Drop outer-joined relations that no mapped column or needed join uses.

        The join plan attaches every edge touching a joined relation until all
        required relations are reached, so it can pick up an optional relation
        nothing reads. A LEFT-joined leaf like that cannot change the result
        rows except by fanning them out, so it is removed; an INNER join filters
        rows and is kept.
        """
        kept = list(ordered_edges)
        while True:
            joined = {driving_id}
            attach: dict[int, tuple[str, str]] = {}
            for index, edge in enumerate(kept):
                left_joined = edge.left_relation_id in joined
                attached = edge.right_relation_id if left_joined else edge.left_relation_id
                join_type = cls._normalize_join_type(edge.join_type)
                if not left_joined:
                    join_type = cls._reverse_join_type(join_type)
                attach[index] = (attached, join_type)
                joined.add(attached)
            touches: dict[str, int] = {}
            for edge in kept:
                for relation_id in (edge.left_relation_id, edge.right_relation_id):
                    touches[relation_id] = touches.get(relation_id, 0) + 1
            removable = next((
                index for index in reversed(range(len(kept)))
                if attach[index][0] not in required_ids and touches.get(attach[index][0], 0) == 1
                and attach[index][1].startswith("LEFT")
            ), None)
            if removable is None:
                return kept
            kept.pop(removable)
