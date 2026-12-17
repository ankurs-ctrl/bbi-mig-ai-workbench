import pytest
from scripts.build_cumulative_overlay import allowed


@pytest.mark.parametrize('name', [
    'client.env', '.env.local', 'services/sttm-builder/.env',
    'infra/snowflake/env/client.env.example', 'nested/private-key.json',
    '.aws/config', 'services/sttm-builder/.venv/bin/python', 'frontend/node_modules/a.js',
    'services/sttm-builder/agent-worker.lock', '../escape.py', '/absolute.py',
    'client_credentials.json', 'key.pem', '.git/config', 'capture.zip',
])
def test_overlay_rejects_configuration_credentials_dependencies_and_private_runtime(name):
    assert not allowed(name)


@pytest.mark.parametrize('name', [
    'infra/snowflake/env/parallel.dev.json', 'infra/snowflake/env/parallel.uat.json',
    'infra/snowflake/env/parallel.uat.durable-v2.json', 'services/sttm-builder/uv.lock',
    'frontend/package-lock.json', 'services/sttm-builder/app/agent_runs/service_connections.py',
])
def test_overlay_preserves_public_profiles_dependency_locks_and_source(name):
    assert allowed(name)
