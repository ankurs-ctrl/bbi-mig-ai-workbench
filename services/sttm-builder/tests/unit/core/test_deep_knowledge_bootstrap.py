from pathlib import Path
from scripts.bootstrap_sttm_metadata_infra import BASE_SQL_FILES, render_sql


def test_knowledge_migration_is_installed_in_configured_metadata_namespace():
    migration=next(p for p in BASE_SQL_FILES if p.name=='20260929_deep_run_knowledge.sql')
    rendered=render_sql(migration.read_text(),'CLIENT.METADATA',warehouse='WH',role='ROLE',database='CLIENT')
    assert 'CREATE TABLE IF NOT EXISTS CLIENT.METADATA.TBL_AGENT_RUN_KNOWLEDGE (' in rendered
    assert 'CREATE OR REPLACE TABLE' not in rendered
    bootstrap=(Path(__file__).resolve().parents[5]/'scripts/bootstrap_sttm_metadata_infra.py').read_text()
    assert 'validate_deep_run_knowledge(connection, namespace)' in bootstrap
