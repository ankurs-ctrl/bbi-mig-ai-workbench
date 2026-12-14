"""Lossless semantic hydration and bounded column documents, without index lag."""
from copy import deepcopy
from functools import lru_cache
import json

import yaml
from sqlglot import exp, parse_one
from app.core.agent_payload_budget import _is_name_echo


def yaml_attributes(text, table_name=None):
    """Only simple column expressions bind physical columns; metrics stay knowledge."""
    try:
        model = yaml.safe_load(text) if isinstance(text, str) else text
    except yaml.YAMLError:
        return "", []
    if not isinstance(model, dict):
        return "", []
    tables = model.get("tables") or [model]
    matches = [table for table in tables if isinstance(table, dict) and (
        not table_name or str((table.get("base_table") or {}).get("table") or table.get("name") or "").upper()
        == str(table_name).upper())]
    # A single-table model may use a logical table name unrelated to its owner.
    if not matches and len(tables) == 1 and isinstance(tables[0], dict):
        matches = tables
    attributes = []
    for table in matches:
        for section in ("dimensions", "time_dimensions", "facts", "metrics"):
            for item in table.get(section) or []:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                if item.get("expr"):
                    try:
                        expression = parse_one(str(item["expr"]), read="snowflake")
                        if not isinstance(expression, exp.Column) or expression.is_star:
                            continue
                        name = expression.name
                    except Exception:
                        continue
                if not name:
                    continue
                attributes.append({"name": name, "data_type": item.get("data_type"),
                    "description": item.get("description"), "summary": item.get("description"),
                    "business_meaning": item.get("description"), "synonyms": item.get("synonyms") or [],
                    "sample_values": item.get("sample_values") or [], "provenance": "registry_yaml"})
    return next((table["description"] for table in matches if table.get("description")), ""), attributes


def hydrate_registry_yaml(model, text=None, table_name=None):
    result = deepcopy(model)
    text = text or (result.get("semantic_view") or result.get("semantic_knowledge") or {}).get("yaml")
    description, parsed = yaml_attributes(text, table_name)
    if description and (not result.get("description") or _is_name_echo(result["description"], table_name)):
        result["description"] = description
    attributes = result.setdefault("attributes", [])
    if not isinstance(attributes, list):
        attributes = result["attributes"] = []
    by_name = {str(item.get("name") or "").upper(): item for item in attributes if isinstance(item, dict)}
    for item in parsed:
        current = by_name.get(item["name"].upper())
        if current is None:
            attributes.append(item)
            by_name[item["name"].upper()] = item
            continue
        authored = any(current.get(key) and not _is_name_echo(current[key], item["name"])
                       for key in ("description", "summary", "business_meaning"))
        authored_text = next((current[key] for key in ("business_meaning", "description", "summary")
                              if current.get(key) and not _is_name_echo(current[key], item["name"])), None)
        for key, value in item.items():
            if key in {"description", "summary", "business_meaning"} and authored_text:
                if not current.get(key) or _is_name_echo(current[key], item["name"]):
                    current[key] = authored_text
                continue
            if key in {"name", "provenance"}:
                continue
            if value and (not current.get(key) or (key in {"description", "summary", "business_meaning"}
                                                   and _is_name_echo(current[key], item["name"]))):
                current[key] = deepcopy(value)
        current.setdefault("provenance", "human_override" if authored else "registry_yaml")
    return result


def catalog_entry(table, column, semantics, *, table_description="", provenance=None):
    values = semantics if isinstance(semantics, list) else [semantics]
    merged = {}
    for item in values:
        if isinstance(item, dict):
            for key, value in item.items():
                if value and (not merged.get(key) or _is_name_echo(merged[key], column)):
                    merged[key] = value
    description = next((merged[key] for key in ("business_meaning", "description", "summary")
                        if merged.get(key) and not _is_name_echo(merged[key], column)), str(column))
    return {"record_id": f"src:{table}.{column}", "table_fqn": table, "column": column,
            "data_type": merged.get("data_type"), "description": description,
            "synonyms": merged.get("synonyms") or [],
            "sample_values": [str(value)[:120] for value in (merged.get("sample_values") or [])[:5]],
            "table_description": table_description,
            "provenance": provenance or merged.get("provenance") or (
                "name_only" if _is_name_echo(description, column) else "column_view")}


@lru_cache(maxsize=32)
def _cached_catalog(bundle_hash, serialized):
    records = json.loads(serialized)
    result = []
    for record in records:
        table = '.'.join(str(record.get(key) or '') for key in ('database', 'schema_name', 'table_name'))
        model = hydrate_registry_yaml(record.get('semantic_model') or {}, table_name=record.get('table_name'))
        result.extend(catalog_entry(table, item['name'], item, table_description=model.get('description') or '')
                      for item in model.get('attributes') or [] if isinstance(item, dict) and item.get('name'))
    return result


def build_catalog(records, *, bundle_hash="", relation_graph=None):
    result = deepcopy(_cached_catalog(bundle_hash, json.dumps(records, sort_keys=True, default=str)))
    for node in (relation_graph or {}).get('nodes') or []:
        if node.get('kind') not in {'CTE', 'DERIVED_SOURCE'}:
            continue
        semantics = {item.get('name') or item.get('column_name'): item for item in node.get('column_semantics') or []}
        for output in node.get('output_columns') or []:
            name = output.get('name')
            if name:
                item = catalog_entry(node.get('alias') or node['relation_id'], name, [output, semantics.get(name, {})],
                                     table_description=node.get('purpose') or node.get('description') or '', provenance='cte')
                item['record_id'] = f"cte:{node['relation_id']}.{name}"
                result.append(item)
    return result


def table_business_description(value):
    """Contextualize a column with table meaning, never profiling or full SQL."""
    if isinstance(value, list):
        return ' | '.join(filter(None, (table_business_description(item) for item in value)))
    if not isinstance(value, dict):
        return ''
    descriptions = [str(value[key]) for key in ('description', 'domain_summary', 'purpose', 'business_context') if value.get(key)]
    for key in ('semantic_model', 'semantics', 'table_semantics'):
        if value.get(key):
            descriptions.append(table_business_description(value[key]))
    return ' | '.join(dict.fromkeys(filter(None, descriptions)))
