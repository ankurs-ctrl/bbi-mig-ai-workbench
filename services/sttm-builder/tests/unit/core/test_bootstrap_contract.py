"""Bootstrap contract for new environments (2.9.6)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
DEPRECATED = {
    "TBL_TABLE_STATS", "TBL_ATTRIBUTE_STATS", "TBL_SEMANTIC_OVERRIDES", "TBL_DBT_CONVERSION",
    "TBL_DBT_VERSIONS", "TBL_DBT_FILES", "TBL_CONVERSATIONS", "VW_FIR_ACTIVE_PROJECT_LINKS",
    "VW_FIR_ACTIVE_MAPPING_LINKS", "VW_FIR_INFERENCES_SEARCH", "VW_FIR_RECOMMENDATIONS_SEARCH",
    "VW_FIR_SEMANTIC_VERSIONS_SEARCH",
}


def _bootstrap_sql_files() -> list[Path]:
    script = (ROOT / "scripts" / "bootstrap_sttm_metadata_infra.py").read_text(encoding="utf-8")
    paths = re.findall(r'ROOT_DIR\s*/\s*"([^"]+\.sql)"', script)
    paths += re.findall(r'ROOT_DIR\s*\n\s*/\s*"([^"]+\.sql)"', script)
    return [ROOT / path for path in dict.fromkeys(paths)]


def _created_objects(paths: list[Path]) -> set[str]:
    created: set[str] = set()
    pattern = re.compile(
        r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TRANSIENT\s+)?(?:TABLE|VIEW|STREAM|TASK|CORTEX\s+SEARCH\s+SERVICE)"
        r"\s+(?:IF\s+NOT\s+EXISTS\s+)?[\w$\".]*?\.?\"?(\w+)\"?\s*(?:\(|AS\b|ON\b|$)",
        re.IGNORECASE | re.MULTILINE,
    )
    for path in paths:
        created.update(name.upper() for name in pattern.findall(path.read_text(encoding="utf-8")))
    return created


def test_learning_trust_columns_exist_for_fresh_and_upgrade_bootstrap() -> None:
    from scripts.bootstrap_sttm_metadata_infra import FIR_SQL_FILES
    schema = ROOT / 'infra/snowflake/fir_system/tables/fir_v2_schema.sql'
    helpers = ROOT / 'infra/snowflake/fir_system/procedures/sp-agent-learning-helpers.sql'
    search = ROOT / 'infra/snowflake/fir_system/cortex_search/fir_search_services.sql'
    assert FIR_SQL_FILES.index(schema) < FIR_SQL_FILES.index(helpers) < FIR_SQL_FILES.index(search)
    sql = schema.read_text(encoding='utf-8')
    create = re.search(r'CREATE TABLE IF NOT EXISTS __STTM_METADATA_NAMESPACE__\.TBL_AGENT_LEARNINGS\s*\((.*?)\n\);', sql, re.S).group(1)
    for column, data_type in [('TRUST_STAGE', 'VARCHAR(64)'), ('EVIDENCE_IDS', 'VARIANT')]:
        assert f'{column} {data_type},' in create
        assert f'ALTER TABLE __STTM_METADATA_NAMESPACE__.TBL_AGENT_LEARNINGS ADD COLUMN IF NOT EXISTS {column} {data_type};' in sql
    assert 'TRUST_STAGE VARCHAR(64) DEFAULT' not in sql
    assert 'CREATE OR REPLACE TABLE __STTM_METADATA_NAMESPACE__.TBL_AGENT_LEARNINGS' not in sql


def test_recipe_search_uses_bootstrap_namespace_and_warehouse() -> None:
    from scripts.bootstrap_sttm_metadata_infra import render_sql
    raw = (ROOT / 'infra/snowflake/automap_recipe_search.sql').read_text(encoding='utf-8')
    for database, warehouse in [('RELEASE_UAT', 'UAT_WH'), ('RELEASE_DEV', 'DEV_WH')]:
        namespace = f'{database}.METADATA'
        rendered = render_sql(raw, namespace, warehouse=warehouse)
        assert f'SERVICE IF NOT EXISTS {namespace}.CSS_AUTOMAP_RECIPES_V1' in rendered
        assert f'FROM {namespace}.TBL_FIR_TARGET_MAPPING_PATTERNS' in rendered
        assert f'WAREHOUSE = {warehouse}' in rendered
        assert 'FFP_HDP_' not in rendered
        assert '__STTM_METADATA_NAMESPACE__' not in rendered
        assert '__WAREHOUSE_NAME__' not in rendered


def test_bootstrap_sql_does_not_retain_dev_object_identifiers() -> None:
    from scripts.bootstrap_sttm_metadata_infra import render_sql
    failures = []
    for path in _bootstrap_sql_files():
        rendered = render_sql(path.read_text(encoding='utf-8'), 'RELEASE_UAT.METADATA',
                              warehouse='UAT_WH', role='UAT_ROLE', database='RELEASE_UAT',
                              semantic_namespace='RELEASE_UAT.SEMANTIC')
        executable = re.sub(r'/\*.*?\*/|--[^\n]*', '', rendered, flags=re.S)
        leaked = re.findall(r'\bFFP_[A-Z0-9_]*_DEV\b', executable, re.I)
        if leaked:
            failures.append((str(path.relative_to(ROOT)), sorted(set(leaked))))
    assert not failures, failures


def test_bootstrap_creates_the_2_9_6_fir_objects() -> None:
    created = _created_objects(_bootstrap_sql_files())
    assert {"TBL_FIR_STREAM_DRAIN", "TBL_FIR_RELATIONSHIP_LEARNINGS", "CSS_FIR_KNOWLEDGE"} <= created


def test_bootstrap_no_longer_creates_deprecated_objects() -> None:
    created = _created_objects(_bootstrap_sql_files())
    assert not (created & DEPRECATED), sorted(created & DEPRECATED)
    grants = (ROOT / "infra/snowflake/fir_system/grants/fir_grants.sql").read_text(encoding="utf-8")
    assert not [name for name in DEPRECATED if name in grants]


def test_deprecation_script_drops_exactly_the_deprecated_objects() -> None:
    script = (ROOT / "infra/snowflake/fir_system/maintenance/20261013_deprecate_unused_objects.sql").read_text(
        encoding="utf-8"
    )
    dropped = set(re.findall(r"DROP\s+(?:TABLE|VIEW)\s+IF\s+EXISTS\s+__STTM_METADATA_NAMESPACE__\.(\w+);", script))
    assert dropped == DEPRECATED
