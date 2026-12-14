"""Explicit DEV-only local authentication using the existing SSO/PAT factory."""
from contextlib import contextmanager


def validate_local_settings(settings):
    if (settings.app_env != 'local' or not settings.local_dev_auth_enabled
            or not settings.resolved_metadata_database.upper().endswith('_DEV')
            or settings.normalized_snowflake_authenticator not in {'externalbrowser', 'programmatic_access_token'}):
        raise ValueError('AUTOMAP_LOCAL_SSO_ENABLED requires local DEV externalbrowser or PAT authentication')


def bind_local_agent(service):
    """Use the authenticated connector token as REST context, never as login credentials."""
    from copy import copy
    from app.core.snowflake import rest_session_context_from_session
    validate_local_settings(service._settings)
    import hmac
    from app.core.automap_runtime import _same_native, _session_identity
    caller = _session_identity(service._session)
    if caller.native_user != service._settings.snowflake_user.upper():
        raise ValueError('Local Auto-map caller must match the configured DEV user')
    # The AGENT dependency owns this session for the lifetime of the request.
    # A separate AUTOMAP login has a different token even for the same caller.
    _same_native(_session_identity(service._query_session), caller)
    auth = rest_session_context_from_session(service._query_session)
    if service._agent._auth_mode != 'snowflake_token' or not hmac.compare_digest(service._agent._token, auth.token):
        raise ValueError('Local Auto-map agent must use its authenticated AGENT session context')
    if service._agent._role and service._agent._role != caller.role:
        raise ValueError('Local Auto-map agent role differs from the authenticated caller')
    agent = copy(service._agent)
    expected = 'https://' + auth.host
    if agent._base_url != expected:
        raise ValueError('Local Auto-map agent and connector account must match')
    agent._auth_mode = 'snowflake_token'
    agent._token = auth.token
    return agent


@contextmanager
def local_session(settings, role=None):
    from app.core.snowflake import get_local_transaction_pool
    from app.core.warehouse_routing import WarehouseWorkload
    validate_local_settings(settings)
    pool = get_local_transaction_pool(settings, role or settings.snowflake_role,
                                      WarehouseWorkload.AUTOMAP, purpose='automap-v3',
                                      maximum=settings.automap_fast_max_in_flight)
    with pool.lease() as client:
        yield client.session


def local_run_spec(settings, stage):
    """Pinned local templates for stateless tests; deployed agents are unchanged."""
    import hashlib
    import json
    from pathlib import Path
    import yaml
    validate_local_settings(settings)
    names = {'source_mapping': 'AGT_SOURCE_MAPPING', 'transformation_rule': 'AGT_TRANSFORMATION_RULE'}
    if stage not in names:
        raise ValueError('Unknown local Auto-map stage')
    root = Path(__file__).resolve().parents[4]
    directory = root / 'infra/snowflake/agents'
    manifest = json.loads((directory / 'agent_spec_manifest.json').read_text())
    entry = manifest['agents'][names[stage]]
    data = (directory / entry['file']).read_bytes()
    if hashlib.sha256(data).hexdigest() != entry['sha256']:
        raise ValueError('Local Auto-map specification hash differs from its manifest')
    spec = yaml.safe_load(data)
    spec.update(tools=[], tool_resources={})
    return spec
