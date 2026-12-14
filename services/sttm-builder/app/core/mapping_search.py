"""Supplement exact mapping evidence with scoped, authoritatively hydrated search."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.core.snowflake_search import SearchUnavailableError, search_service

logger = logging.getLogger(__name__)


def _object(value: Any) -> dict:
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def _one_of(column: str, values: list[str]) -> dict:
    return {"@or": [{"@eq": {column: value}} for value in values]}


class MappingSearchService:
    def __init__(self, session: Any, settings: Any):
        self.session = session
        self.settings = settings

    def discover(self, *, project_id: str, sttm_id: str | None, target_table: str,
                 target_columns: list[str], source_tables: list[str],
                 target_profiles: dict[str, str] | None = None,
                 linked_project_ids: list[str] | None = None,
                 query_refinement: str = "", excluded_ids: list[str] | None = None) -> dict:
        evidence: dict[str, dict] = {}
        candidates: dict[str, list[str]] = {}
        diagnostics: dict[str, Any] = {"errors": [], "rejected_ids": [], "query_count": 0,
                                      "returned_hit_count": 0, "canonical_read_count": 0, "source_candidate_counts": {}}
        recipe_service = self.settings.qualify_metadata_object_name(self.settings.automap_recipe_search_service)
        knowledge_service = self.settings.qualify_metadata_object_name("CSS_FIR_KNOWLEDGE")
        for target in target_columns:
            # The selected-table filter expresses scope. Adding every table name
            # to the query makes unrelated columns win on lexical table matches.
            query = " ".join([target_table.rsplit(".", 1)[-1], target,
                              (target_profiles or {}).get(target, ""), query_refinement])
            recipes = self._search(recipe_service, query, ["PATTERN_ID"], {"@and": [
                {"@eq": {"TARGET_TABLE": target_table.upper()}},
                {"@eq": {"TARGET_COLUMN": target.upper()}},
                {"@or": [_one_of("SCOPE", ["client", "source_system", "target_standard"]),
                         {"@and": [{"@eq": {"SCOPE": "project"}}, {"@eq": {"PROJECT_ID": project_id}}]},
                         {"@and": [{"@eq": {"SCOPE": "mapping"}}, {"@eq": {"STTM_ID": sttm_id or ""}}]}]},
            ]}, diagnostics)
            for hit in recipes:
                if hit.get("PATTERN_ID") and str(hit["PATTERN_ID"]) not in (excluded_ids or []):
                    evidence.setdefault(str(hit["PATTERN_ID"]), {"kind": "recipe", "targets": []})["targets"].append(target)
            # These legacy documents locate records only. Never use their excerpts
            # as authority: the view stamps all agent learnings as validated.
            hits = self._search(knowledge_service, query, ["KNOWLEDGE_ID", "KNOWLEDGE_TYPE"], {"@and": [
                {"@eq": {"STATUS": "active"}},
                _one_of("PROJECT_ID", [project_id]),
                _one_of("KNOWLEDGE_TYPE", ["recommendation", "agent_learning", "inference"]),
            ]}, diagnostics)
            for hit in hits:
                if hit.get("KNOWLEDGE_ID") and str(hit["KNOWLEDGE_ID"]) not in (excluded_ids or []):
                    evidence.setdefault(str(hit["KNOWLEDGE_ID"]), {"kind": hit.get("KNOWLEDGE_TYPE"), "targets": []})["targets"].append(target)
            if self.settings.automap_column_search_service and source_tables:
                table_filters = []
                for table in source_tables:
                    parts = table.split(".")
                    if len(parts) == 3:
                        table_filters.append({"@and": [{"@eq": {key: value.upper()}} for key, value in
                                                       zip(("DB_NAME", "SCHEMA_NAME", "TABLE_NAME"), parts)]})
                if table_filters:
                    hits = self._search(self.settings.automap_column_search_service, query,
                                        ["DB_NAME", "SCHEMA_NAME", "TABLE_NAME", "COLUMN_NAME"],
                                        {"@or": table_filters}, diagnostics, limit=12)
                    allowed = {table.upper() for table in source_tables}
                    candidates[target.upper()] = [
                        ".".join(str(hit[key]) for key in ("DB_NAME", "SCHEMA_NAME", "TABLE_NAME", "COLUMN_NAME"))
                        for hit in hits if all(hit.get(key) for key in ("DB_NAME", "SCHEMA_NAME", "TABLE_NAME", "COLUMN_NAME"))
                        and ".".join(str(hit[key]) for key in ("DB_NAME", "SCHEMA_NAME", "TABLE_NAME")).upper() in allowed
                    ]
                    diagnostics["source_candidate_counts"][target.upper()] = len(candidates[target.upper()])
        hydrated = self._hydrate(evidence, project_id, sttm_id, target_table, diagnostics)
        diagnostics["status"] = "degraded" if diagnostics["errors"] else "available" if hydrated or any(candidates.values()) else "no_match"
        diagnostics["hydrated_ids"] = [item["knowledge_id"] for item in hydrated]
        diagnostics["returned_id_count"] = len(evidence)
        return {"evidence": hydrated, "source_candidates": candidates, "diagnostics": diagnostics}

    def _search(self, service, query, columns, filters, diagnostics, limit=6):
        # A failed service is tried once per preparation, not once per target.
        if any(item["service"] == service for item in diagnostics["errors"]):
            return []
        diagnostics["query_count"] += 1
        try:
            hits = search_service(self.session, service, query=query, columns=columns, filters=filters, limit=limit)
            if not isinstance(hits, list) or len(hits) > limit:
                raise ValueError("Search response exceeded its requested hit limit")
            diagnostics["returned_hit_count"] += len(hits)
            return hits
        except Exception as exc:
            error = {"service": service, "error_type": type(exc).__name__}
            if isinstance(exc, SearchUnavailableError):
                error.update(exc.diagnostics())
            diagnostics["errors"].append(error)
            logger.warning("Mapping Search unavailable: %s", json.dumps(error, sort_keys=True))
            return []

    def _hydrate(self, evidence, project_id, sttm_id, target_table, diagnostics):
        result = []
        tables = {
            "recipe": ("TBL_FIR_TARGET_MAPPING_PATTERNS", "PATTERN_ID"),
            "recommendation": ("TBL_FIR_AGENT_RECOMMENDATIONS", "AGENT_RECOMMENDATION_ID"),
            "agent_learning": ("TBL_AGENT_LEARNINGS", "LEARNING_ID"),
            "inference": ("TBL_WORKBENCH_INFERENCES", "INFERENCE_ID"),
        }
        for kind, (table, key) in tables.items():
            ids = [identifier for identifier, hit in evidence.items() if hit["kind"] == kind]
            if not ids:
                continue
            try:
                # The caller's session re-checks access and live lifecycle. Search
                # filters are relevance guards, not an authorization boundary.
                diagnostics["canonical_read_count"] += 1
                rows = self.session.sql(
                    f"SELECT * FROM {self.settings.qualify_metadata_object_name(table)} "
                    f"WHERE {key} IN ({','.join('?' for _ in ids)}) AND STATUS = 'active'", params=ids,
                ).collect()
                records = [row.as_dict() for row in rows]
                receipt_ids = set()
                if kind == "agent_learning":
                    from app.core.learning_receipts import verify_receipts
                    receipt_ids = verify_receipts(self.session, self.settings, [
                        (str(data[key]), _object(data.get("ATTRIBUTES")), _object(data.get("ENTITY_IDS")))
                        for data in records if _object(data.get("ATTRIBUTES")).get("learning_contract_version")])
                for data in records:
                    identifier = str(data[key])
                    if identifier not in evidence:
                        continue
                    if (kind == "agent_learning" and _object(data.get("ATTRIBUTES")).get("learning_contract_version")
                            and identifier not in receipt_ids):
                        diagnostics["rejected_ids"].append(identifier)
                        continue
                    item = self._eligible(kind, data, project_id, sttm_id, target_table)
                    if item is None:
                        diagnostics["rejected_ids"].append(identifier)
                        continue
                    requested_targets = sorted(set(evidence[identifier]["targets"]))
                    if kind != "recipe":
                        from app.core.mapping_context import _targets
                        owned_targets = _targets(item.get("payload") or {})
                        # A Search query is not target ownership evidence.
                        requested_targets = [target for target in requested_targets if target.upper() in owned_targets]
                        if not requested_targets:
                            diagnostics["rejected_ids"].append(identifier)
                            continue
                    result.append({"knowledge_id": identifier, "knowledge_type": kind,
                                   "target_columns": requested_targets,
                                   "retrieval_mode": "search_hydrated", **item})
            except Exception as exc:
                diagnostics["errors"].append({"service": f"hydrate:{kind}", "error_type": type(exc).__name__})
        return result

    @staticmethod
    def _eligible(kind, data, project_id, sttm_id, target_table):
        if data.get("SUPERSEDED_BY") or data.get("CONTRADICTION_COUNT", 0):
            return None
        if kind == "recipe":
            if str(data.get("VALIDATION_STATUS") or "").lower() not in {"accepted", "validated", "published"}:
                return None
            scope = str(data.get("SCOPE") or "").lower()
            # Match exact retrieval's shared scopes. These are candidate IDs,
            # not approved rules: retrieve_candidates subsequently checks the
            # current source, type, grain and relationship dependencies.
            if scope not in {"client", "source_system", "target_standard"} and not (
                scope == "project" and str(data.get("PROJECT_ID")) == project_id
            ) and not (
                scope == "mapping" and sttm_id and str(data.get("STTM_ID")) == sttm_id
            ):
                return None
            if str(data.get("TARGET_TABLE") or "").upper() != target_table.upper():
                return None
            provenance = _object(data.get("PATTERN_PAYLOAD")).get("provenance") or {}
            if provenance.get("evidence_class") in {"unvalidated_authored_sql", "unvalidated_authored_mapping_workbook"}:
                return None
            return {"pattern_id": data["PATTERN_ID"], "content_hash": data.get("CONTENT_HASH"),
                    "requires_applicability_check": True}
        attributes = _object(data.get("ATTRIBUTES"))
        entities = _object(data.get("ENTITY_IDS"))
        owner = data.get("PROJECT_ID") or entities.get("project_id") or attributes.get("project_id")
        if str(owner or "") != project_id:
            return None
        mapping = data.get("STTM_ID") or entities.get("sttm_id")
        if mapping and str(mapping) != str(sttm_id or ""):
            return None
        status = str(data.get("TRUST_STAGE") or data.get("VALIDATION_STATUS") or attributes.get("validation_status") or "").lower()
        if attributes.get("learning_contract_version"):
            from app.core.learning_evidence import capture_attributes
            verified = capture_attributes(attributes, {"project_id": owner, "sttm_id": mapping})
            if verified["trust_stage"] != status:
                return None
        if status not in {"accepted", "approved", "corrected", "validated", "published", "promoted"}:
            return None
        payload = _object(data.get("AGENT_PAYLOAD") or data.get("STRUCTURED_ANSWER")) or attributes
        target = data.get("TARGET_FQN") or attributes.get("target_table") or payload.get("target_table")
        if target and str(target).upper() != target_table.upper():
            return None
        if str(payload.get("contradiction_status") or "").lower() in {"rejected", "contradicted", "suppressed"}:
            return None
        canonical_column = data.get("TARGET_COLUMN") or attributes.get("target_column") or attributes.get("target_attribute")
        if canonical_column and not payload.get("target_column"):
            payload = {**payload, "target_column": canonical_column}
        return {"summary": data.get("SUMMARY") or data.get("EVIDENCE_SUMMARY"),
                "payload": payload, "validation_status": status, "version": str(data.get("UPDATED_AT") or data.get("CREATED_AT"))}