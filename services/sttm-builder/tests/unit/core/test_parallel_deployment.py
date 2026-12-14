"""Offline deployment tests; all profiles/credentials are synthetic temp files."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest
import yaml
from dotenv import dotenv_values

from scripts.render_spcs_spec import (
    DEPLOYMENT_SCOPES, PARALLEL_DEFAULTS, PARALLEL_FIELDS, _OPTIONAL_TEMPLATE_DEFAULTS,
    load_parallel_profile, render_template, validate_parallel_settings,
)

ROOT = Path(__file__).resolve().parents[5]
SCRIPTS = ROOT / "scripts"
SPECS = ROOT / "infra/snowflake/service-specs"
PROTECTED = ("deploy_spcs_client_snow_safe.ps1", "deploy_spcs_client_snow_single_service.ps1")
DEV_REQUIRED_EXPORTS = {
    "STTM_MAPPING_BULK_WRITE_V1": "true",
    "TABLE_SELECTION_CACHE_SECONDS": "28800",
    "TABLE_SELECTION_STALE_IF_ERROR_SECONDS": "86400",
}


def profile(environment="DEV", enabled=True):
    scope = dict(DEPLOYMENT_SCOPES[environment], connection="synthetic-connection")
    prefix = f"{scope['database']}.{scope['schema']}."
    settings = {
        "AUTOMAP_PARALLEL_CONTEXT_V1": enabled,
        "AUTOMAP_CONTEXT_RETRIEVAL_V1": True,
        "AUTOMAP_CONTEXT_BATCH_COUNT": 3,
        "SNOWFLAKE_WRITE_LEASE_POOL_V1": enabled,
        "AUTO_MAPPING_WORKER_MAX_CONCURRENCY": 2,
        "AUTO_MAPPING_PROXY_MAX_IN_FLIGHT": 2,
        "AUTO_MAPPING_PROXY_BATCH_SIZE": 6,
        "AUTO_MAP_PIPELINE_V2": False,
    }
    if enabled:
        settings.update({
            "AUTOMAP_PARALLEL_TEST_AGENT": prefix + "AGT_AUTOMAP_SCAN_DEV_TEST",
            "AUTOMAP_PARALLEL_PERMIT_TABLE_FQN": prefix + "PERMITS_TEST",
            "AUTOMAP_PARALLEL_ARCHIVE_TABLE_FQN": prefix + "ARCHIVE_TEST",
            "AUTOMAP_PARALLEL_ACCOUNT_NAMESPACE": scope["account_namespace"],
            "AUTOMAP_PARALLEL_POOL_EPOCH": "11111111-1111-4111-8111-111111111111",
            "AUTOMAP_PARALLEL_POOL_CAPACITY": 2,
            "AUTOMAP_PARALLEL_MAX_WORKERS": 2,
            "AUTOMAP_PARALLEL_MAX_CALLS": 8,
            "AUTOMAP_PARALLEL_MAX_REDUCTION_ROUNDS": 2,
        })
    return {"environment": environment, "scope": scope, "settings": settings}


def env_values(environment="DEV"):
    values = dict(dotenv_values(ROOT / "infra/snowflake/env/client.env.example", interpolate=False))
    scope = profile(environment)["scope"]
    for name in ("database", "schema", "role", "connection"):
        values["SNOWFLAKE_" + name.upper()] = scope[name]
    account = scope["account_namespace"].replace(".", "-")
    host = account.lower().replace("_", "-") + ".snowflakecomputing.com"
    values.update(SNOWFLAKE_ACCOUNT=account, SNOWFLAKE_REST_HOST=host,
                  SNOWFLAKE_REGISTRY_HOST=host.replace(".snowflakecomputing.com", ".registry.snowflakecomputing.com"),
                  SNOWFLAKE_OAUTH_AUTHORIZE_URL=f"https://{host}/oauth/authorize",
                  SNOWFLAKE_OAUTH_TOKEN_URL=f"https://{host}/oauth/token-request",
                  SNOWFLAKE_OAUTH_REDIRECT_URI="https://app.example.test/api/v1/auth/callback")
    return values


def write_profile(tmp_path, document):
    path = tmp_path / "parallel.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def render_values(environment="DEV"):
    values = env_values(environment)
    for name in ("webapp", "automap-worker"):
        text = (SPECS / f"{name}.yaml.tmpl").read_text(encoding="utf-8")
        for key in re.findall(r"\$\{([A-Z][A-Z0-9_]*)\}", text):
            if key not in PARALLEL_FIELDS:
                values.setdefault(key, "synthetic")
    values.update(IMAGE_TAG="offline-test", SNOWFLAKE_OAUTH_SECRET_MAPPINGS="",
                  COCO_SIDECAR_ENABLED="false")
    return values


@pytest.mark.parametrize("name", ["webapp", "automap-worker"])
def test_current_templates_default_parallel_off(name):
    values = render_values()
    for key in PARALLEL_DEFAULTS:
        values.pop(key, None)
    values.pop("STTM_MAPPING_BULK_WRITE_V1", None)
    rendered = render_template((SPECS / f"{name}.yaml.tmpl").read_text(), values)
    container = yaml.safe_load(rendered)["spec"]["containers"][0]
    assert {key: container["env"][key] for key in PARALLEL_DEFAULTS} == PARALLEL_DEFAULTS
    assert container["env"]["STTM_MAPPING_BULK_WRITE_V1"] == "false"
    assert "SNOWFLAKE_ACCOUNT" not in container["env"]  # keep SPCS account injection
    assert "${" not in rendered


@pytest.mark.parametrize("environment", ["DEV", "UAT"])
@pytest.mark.parametrize("capacity", [1, 2, 4, 8, 32])
def test_all_overlay_fields_reach_both_containers(tmp_path, environment, capacity):
    document = profile(environment)
    document["settings"].update(AUTOMAP_PARALLEL_POOL_CAPACITY=capacity, AUTOMAP_PARALLEL_MAX_WORKERS=capacity)
    path = write_profile(tmp_path, document)
    values = render_values(environment)
    values.update(AUTOMAP_DEPLOY_PROFILE_FILE=str(path), AUTOMAP_DEPLOY_ENVIRONMENT=environment)
    # The protected pipeline overwrites these; the renderer must still use JSON.
    values["AUTO_MAPPING_PROXY_MAX_IN_FLIGHT"] = "5"
    overrides = load_parallel_profile(path, environment, values)
    for name in ("webapp", "automap-worker"):
        rendered = render_template((SPECS / f"{name}.yaml.tmpl").read_text(), values)
        actual = yaml.safe_load(rendered)["spec"]["containers"][0]["env"]
        assert {key: actual[key] for key in PARALLEL_FIELDS} == {
            key: overrides.get(key, values.get(key)) for key in PARALLEL_FIELDS
        }
        assert actual["SNOWFLAKE_REST_HOST"] == values["SNOWFLAKE_REST_HOST"]


@pytest.mark.parametrize("key,value", [
    ("AUTOMAP_PARALLEL_TEST_AGENT", "OTHER.SCHEMA.AGENT"),
    ("AUTOMAP_PARALLEL_TEST_AGENT", '"D"."S"."A"'),
    ("AUTOMAP_PARALLEL_TEST_AGENT", "D.S.A;DROP"),
    ("AUTOMAP_PARALLEL_TEST_AGENT", "D.S.A\nINJECT: true"),
    ("AUTOMAP_PARALLEL_TEST_AGENT", "D.S"),
    ("AUTOMAP_PARALLEL_ACCOUNT_NAMESPACE", "MHSUEJT.OTHER"),
    ("AUTOMAP_PARALLEL_POOL_EPOCH", "invalid"),
    ("AUTOMAP_PARALLEL_POOL_EPOCH", "00000000-0000-0000-0000-000000000000"),
    ("AUTOMAP_PARALLEL_POOL_CAPACITY", 0),
    ("AUTOMAP_PARALLEL_POOL_CAPACITY", 33),
    ("AUTOMAP_PARALLEL_POOL_CAPACITY", True),
    ("AUTOMAP_PARALLEL_POOL_CAPACITY", 2.0),
    ("AUTOMAP_PARALLEL_POOL_CAPACITY", "2"),
    ("AUTOMAP_PARALLEL_POOL_CAPACITY", 1),
    ("AUTOMAP_PARALLEL_MAX_WORKERS", 9),
    ("AUTOMAP_PARALLEL_MAX_CALLS", 65),
    ("AUTOMAP_PARALLEL_MAX_REDUCTION_ROUNDS", -1),
    ("AUTOMAP_CONTEXT_BATCH_COUNT", 5),
    ("AUTOMAP_CONTEXT_BATCH_COUNT", 2),
    ("AUTO_MAPPING_PROXY_MAX_IN_FLIGHT", 0),
    ("AUTO_MAPPING_WORKER_MAX_CONCURRENCY", 17),
    ("AUTO_MAPPING_PROXY_MAX_IN_FLIGHT", 17),
    ("AUTOMAP_PARALLEL_CONTEXT_V1", "true"),
    ("SNOWFLAKE_WRITE_LEASE_POOL_V1", False),
    ("AUTOMAP_CONTEXT_RETRIEVAL_V1", False),
    ("SNOWFLAKE_PASSWORD", "never-log-this"),
    ("SNOWFLAKE_REST_HOST", "other.example.test"),
])
def test_invalid_overlay_rejected_without_values_in_errors(tmp_path, key, value):
    document = profile()
    document["settings"][key] = value
    with pytest.raises(ValueError) as exc:
        load_parallel_profile(write_profile(tmp_path, document), "DEV", env_values())
    assert "never-log-this" not in str(exc.value)


@pytest.mark.parametrize("environment", ["DEV", "UAT"])
@pytest.mark.parametrize("field", ["SNOWFLAKE_ACCOUNT", "SNOWFLAKE_DATABASE", "SNOWFLAKE_SCHEMA",
                                   "SNOWFLAKE_ROLE", "SNOWFLAKE_CONNECTION", "SNOWFLAKE_REST_HOST", "SNOWFLAKE_REGISTRY_HOST",
                                   "SNOWFLAKE_OAUTH_AUTHORIZE_URL", "SNOWFLAKE_OAUTH_TOKEN_URL"])
def test_existing_env_scope_must_match(tmp_path, environment, field):
    values = env_values(environment)
    values[field] = "wrong-account-or-secret-value"
    with pytest.raises(ValueError) as exc:
        load_parallel_profile(write_profile(tmp_path, profile(environment)), environment, values)
    assert values[field] not in str(exc.value)


def test_duplicate_keys_and_unknown_top_level_rejected(tmp_path):
    path = tmp_path / "duplicate.json"
    path.write_text('{"environment":"DEV","environment":"UAT"}')
    with pytest.raises(ValueError, match="duplicate-free"):
        load_parallel_profile(path, "DEV", env_values())
    document = profile()
    document["secret"] = "never-log-this"
    with pytest.raises(ValueError):
        load_parallel_profile(write_profile(tmp_path, document), "DEV", env_values())


def test_off_overlay_discards_ambient_parallel_and_write_lease(tmp_path):
    values = env_values()
    values.update(AUTOMAP_PARALLEL_CONTEXT_V1="true", SNOWFLAKE_WRITE_LEASE_POOL_V1="true",
                  AUTOMAP_PARALLEL_POOL_CAPACITY="8")
    document = profile(enabled=False)
    document["settings"] = {}
    assert load_parallel_profile(write_profile(tmp_path, document), "DEV", values)["AUTOMAP_PARALLEL_POOL_CAPACITY"] == "0"


@pytest.mark.parametrize("key,value", [
    ("AUTOMAP_FAST_PATH_V1", value) for value in ("true", 1, 0, None, [], {})
] + [
    ("AUTOMAP_FAST_PROJECT_IDS", value) for value in
    (None, 501, ["501"], ["*"], "501,*", "*,501", "**", " *", "* ", "*\n", "0", "0501", "+501", "-501", "501.0", "5e2",
     "\u0665\u0660\u0661", "\uff15\uff10\uff11", " 501", "501 ", "501\n", "501,,502", "501,", ",501", "501,501",
     "test-project", "501;502", "501\"\nINJECT: true", "${SECRET}", "[501]", "9" * 39,
     ",".join(str(number) for number in range(1, 34)))
] + [
    ("AUTOMAP_FAST_CANARY_REVISION", value) for value in
    (None, 1, [], "a" * 65, "bad revision", "revision\n", "${SECRET}", "\"\nINJECT: true", "/tmp/revision")
] + [("AUTOMAP_FAST_PROJECT_ID", "501"), ("AUTOMAP_FAST_UNKNOWN_FLAG", True)])
def test_fast_profile_rejects_bad_types_injection_and_unknown_fields(tmp_path, key, value):
    document = profile()
    document["settings"][key] = value
    with pytest.raises(ValueError):
        load_parallel_profile(write_profile(tmp_path, document), "DEV", env_values())


@pytest.mark.parametrize("key,value", [
    ("AUTOMAP_FAST_PATH_V1", "TRUE"), ("AUTOMAP_FAST_PATH_V1", "1"),
    ("AUTOMAP_FAST_PATH_V1", True), ("AUTOMAP_FAST_PATH_V1", []),
    ("AUTOMAP_FAST_PROJECT_IDS", "*,501"), ("AUTOMAP_FAST_PROJECT_IDS", "501\"\nINJECT: true"),
    ("AUTOMAP_FAST_PROJECT_IDS", "501\n"), ("AUTOMAP_FAST_PROJECT_IDS", "${SECRET}"),
    ("AUTOMAP_FAST_CANARY_REVISION", "\"\nINJECT: true"),
])
def test_fast_direct_template_values_validate_without_parallel_placeholder(key, value):
    # A minimal future template must not bypass validation of the new fields.
    with pytest.raises(ValueError):
        render_template(f'env:\n  {key}: "${{{key}}}"\n', {key: value})


@pytest.mark.parametrize("projects", ["1", "501,502", "9" * 38,
    ",".join(str(number) for number in range(1, 33)),
    ",".join("9" * 36 + f"{number:02d}" for number in range(1, 33))])
def test_fast_profile_csv_matches_runtime_parser(tmp_path, projects):
    from app.core.config import Settings
    document = profile()
    document["settings"].update(AUTOMAP_FAST_PATH_V1=True, AUTOMAP_FAST_PROJECT_IDS=projects,
                                AUTOMAP_FAST_CANARY_REVISION="canary_1.0-a")
    overrides = load_parallel_profile(write_profile(tmp_path, document), "DEV", env_values())
    actual = Settings(_env_file=None, **overrides)
    assert actual.automap_fast_path_v1 is True
    assert actual.automap_fast_project_ids == projects
    assert actual.automap_fast_canary_revision == "canary_1.0-a"


@pytest.mark.parametrize("environment", ["DEV", "UAT"])
@pytest.mark.parametrize("enabled", [False, True])
def test_standalone_global_scope_renders_identically_for_backend_and_worker(tmp_path, environment, enabled):
    from app.core.automap_batch import fast_project_enabled
    from app.core.config import Settings

    document = profile(environment)
    document["settings"].update(AUTOMAP_FAST_PATH_V1=enabled, AUTOMAP_FAST_PROJECT_IDS="*")
    path = write_profile(tmp_path, document)
    values = render_values(environment)
    values.update(AUTOMAP_DEPLOY_PROFILE_FILE=str(path), AUTOMAP_DEPLOY_ENVIRONMENT=environment,
                  AUTOMAP_FAST_PROJECT_IDS="501", **DEV_REQUIRED_EXPORTS,
                  SNOWFLAKE_WORKBENCH_CONVERSATION_AGENT="D.S.AGENT",
                  AUTO_MAPPING_SERVICE_URL="http://worker.internal:8000")
    for name in ("webapp", "automap-worker"):
        rendered = render_template((SPECS / f"{name}.yaml.tmpl").read_text(), values)
        container_env = yaml.safe_load(rendered)["spec"]["containers"][0]["env"]
        actual = Settings(_env_file=None, **container_env)
        assert actual.automap_fast_project_ids == "*"
        assert actual.automap_fast_path_v1 is enabled
        for project in ("301", "501", "502"):
            assert fast_project_enabled(actual, project) is enabled


def test_fast_enabled_profile_cannot_inherit_ambient_project_allowlist(tmp_path):
    document = profile()
    document["settings"]["AUTOMAP_FAST_PATH_V1"] = True
    values = env_values()
    values["AUTOMAP_FAST_PROJECT_IDS"] = "501"
    with pytest.raises(ValueError, match="requires explicit AUTOMAP_FAST_PROJECT_IDS"):
        load_parallel_profile(write_profile(tmp_path, document), "DEV", values)


@pytest.mark.parametrize("explicit_off", [False, True])
def test_fast_profile_rollback_overrides_ambient_without_changing_other_settings(tmp_path, explicit_off):
    values = render_values()
    values.update(AUTOMAP_FAST_PATH_V1="true", AUTOMAP_FAST_PROJECT_IDS="501,502",
                  AUTOMAP_FAST_CANARY_REVISION="stale-ambient")
    document = profile()
    if explicit_off:
        document["settings"].update(AUTOMAP_FAST_PATH_V1=False, AUTOMAP_FAST_PROJECT_IDS="501",
                                    AUTOMAP_FAST_CANARY_REVISION="rollback-501")
    path = write_profile(tmp_path, document)
    values.update(AUTOMAP_DEPLOY_PROFILE_FILE=str(path), AUTOMAP_DEPLOY_ENVIRONMENT="DEV")
    for name in ("webapp", "automap-worker"):
        rendered = render_template((SPECS / f"{name}.yaml.tmpl").read_text(), values)
        actual = yaml.safe_load(rendered)["spec"]["containers"][0]["env"]
        assert actual["AUTOMAP_FAST_PATH_V1"] == "false"
        assert actual["AUTOMAP_FAST_PROJECT_IDS"] == ("501" if explicit_off else "")
        assert actual["AUTOMAP_FAST_CANARY_REVISION"] == ("rollback-501" if explicit_off else "")
        assert actual["AUTOMAP_PARALLEL_POOL_CAPACITY"] == "2"
        assert actual["AUTOMAP_PARALLEL_MAX_WORKERS"] == "2"


def test_flag_on_requires_explicit_write_lease_in_json(tmp_path):
    document = profile()
    del document["settings"]["SNOWFLAKE_WRITE_LEASE_POOL_V1"]
    values = env_values()
    values["SNOWFLAKE_WRITE_LEASE_POOL_V1"] = "true"
    with pytest.raises(ValueError, match="explicit SNOWFLAKE_WRITE_LEASE_POOL_V1"):
        load_parallel_profile(write_profile(tmp_path, document), "DEV", values)


@pytest.mark.parametrize("host", ["https://mhsuejt-gd01711.snowflakecomputing.com", "evil.example.test",
                                  "mhsuejt-gd01711.snowflakecomputing.com:443", "mhsuejt-gd01711.snowflakecomputing.com/path"])
def test_host_only_canonical_guard(tmp_path, host):
    values = env_values()
    values["SNOWFLAKE_REST_HOST"] = host
    with pytest.raises(ValueError, match="canonical account"):
        load_parallel_profile(write_profile(tmp_path, profile()), "DEV", values)


@pytest.fixture
def powershell():
    executable = shutil.which("pwsh") or shutil.which("powershell")
    if not executable:
        pytest.skip("PowerShell required for wrapper execution tests")
    return executable


@pytest.fixture
def isolated_repo(tmp_path):
    repo = tmp_path / "repo with spaces"
    for relative in ("scripts", "infra/snowflake/service-specs", "infra/snowflake/agents"):
        (repo / relative).mkdir(parents=True, exist_ok=True)
    for name in (*PROTECTED, "render_spcs_spec.py", "deploy_parallel_automap.ps1"):
        shutil.copyfile(SCRIPTS / name, repo / "scripts" / name)
    for name in ("webapp", "automap-worker"):
        shutil.copyfile(SPECS / f"{name}.yaml.tmpl", repo / "infra/snowflake/service-specs" / f"{name}.yaml.tmpl")
    for name in ("source_mapping", "transformation_rule"):
        (repo / "infra/snowflake/agents" / f"agent_spec_{name}.yaml").write_text("synthetic")
    return repo


@pytest.fixture
def deployment_repo(isolated_repo, environment):
    if environment == "DEV":
        # UAT deliberately retains an older, inactive safe deployer. Model the
        # DEV export contract only in its temporary test double; leave the real
        # baseline to the independent integration test below.
        target = isolated_repo / "scripts" / PROTECTED[0]
        source = target.read_text()
        exports = "\n".join(f"$env:{key} = '{value}'" for key, value in DEV_REQUIRED_EXPORTS.items())
        assert source.count("New-Item -ItemType Directory") == 1
        target.write_text(source.replace("New-Item -ItemType Directory",
                                         exports + "\nNew-Item -ItemType Directory", 1))
    return isolated_repo


def run_wrapper(powershell, isolated_repo, tmp_path, document, values, *, validate=True, expect_failure=False):
    env_file = tmp_path / "existing profile.env"
    env_file.write_text("\n".join(f'{key}="{value}"' for key, value in values.items()), encoding="utf-8")
    overlay = write_profile(tmp_path, document)
    wrapper = isolated_repo / "scripts/deploy_parallel_automap.ps1"
    # Execute within a harness so finally/restoration can be tested in-process.
    harness = tmp_path / "harness.ps1"
    harness.write_text(f"""
$ErrorActionPreference = 'Stop'
$env:AUTOMAP_PARALLEL_CONTEXT_V1 = 'ambient-sentinel'
$env:SNOWFLAKE_WRITE_LEASE_POOL_V1 = 'ambient-sentinel'
$before = @{{}}
foreach ($item in [Environment]::GetEnvironmentVariables('Process').GetEnumerator()) {{ $before[$item.Key] = $item.Value }}
$failed = $false
try {{
    & '{wrapper}' -Environment {document['environment']} -EnvFile '{env_file}' -ImageTag offline-test -ProfileFile '{overlay}' {'-ValidateOnly' if validate else '-SkipBuild -SkipLogin'}
}} catch {{ $failed = $true; Write-Output $_.Exception.Message }}
$after = [Environment]::GetEnvironmentVariables('Process')
if ($before.Count -ne $after.Count) {{ throw ('Environment keys changed: ' + ((Compare-Object @($before.Keys) @($after.Keys) | ForEach-Object {{ $_.InputObject }}) -join ',')) }}
foreach ($key in $before.Keys) {{ if ($before[$key] -cne $after[$key]) {{ throw 'Environment value changed' }} }}
if ($failed -ne ${str(expect_failure).lower()}) {{ throw 'Unexpected wrapper outcome' }}
Write-Output 'RESTORED'
""", encoding="utf-8")
    before = env_file.read_bytes()
    child_environment = dict(os.environ)
    child_environment["AUTOMAP_CONTEXT_BATCH_COUNT"] = ""  # Windows preserves inherited empty values.
    result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-File", str(harness)],
                            text=True, capture_output=True, timeout=40, env=child_environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RESTORED" in result.stdout
    assert "never-log-this" not in result.stdout + result.stderr
    assert env_file.read_bytes() == before
    return result


@pytest.mark.parametrize("environment", ["DEV", "UAT"])
@pytest.mark.parametrize("enabled", [False, True])
def test_wrapper_validate_only_no_external_commands(powershell, deployment_repo, tmp_path, environment, enabled):
    before = {name: hashlib.sha256((SCRIPTS / name).read_bytes()).hexdigest() for name in PROTECTED}
    values = env_values(environment)
    values["SNOWFLAKE_PASSWORD"] = "never-log-this"
    result = run_wrapper(powershell, deployment_repo, tmp_path, profile(environment, enabled), values)
    assert "webapp and worker specs rendered" in result.stdout
    assert not (deployment_repo / "artifacts").exists()
    assert {name: hashlib.sha256((SCRIPTS / name).read_bytes()).hexdigest() for name in PROTECTED} == before


@pytest.mark.parametrize("enabled", [False, True])
def test_wrapper_real_dev_baseline_requires_exports(powershell, isolated_repo, tmp_path, enabled):
    target = isolated_repo / "scripts" / PROTECTED[0]
    baseline = target.read_bytes()
    source = baseline.decode("utf-8-sig")
    # Missing exports only block rendering when the merged renderer has no default.
    missing = [key for key in DEV_REQUIRED_EXPORTS
               if key not in _OPTIONAL_TEMPLATE_DEFAULTS
               and not re.search(rf"(?im)^\s*\$env:{key}\s*=", source)]
    values = env_values()
    for key in DEV_REQUIRED_EXPORTS:
        values.pop(key, None)
    result = run_wrapper(powershell, isolated_repo, tmp_path, profile(enabled=enabled),
                         values, expect_failure=bool(missing))
    if missing:
        assert "Parallel service spec validation failed; nothing deployed." in result.stdout
        assert "SPCS template contains unresolved environment variables: " + ", ".join(sorted(missing)) in result.stderr
        assert "specs rendered" not in result.stdout
    else:
        assert "webapp and worker specs rendered" in result.stdout
    assert target.read_bytes() == baseline
    assert not (isolated_repo / "artifacts").exists()


@pytest.mark.parametrize("environment", ["DEV"])
@pytest.mark.parametrize("missing", [
    "BACKEND_READ_CACHE_V1",
    "TABLE_SELECTION_CACHE_SECONDS",
    "TABLE_SELECTION_STALE_IF_ERROR_SECONDS",
])
def test_wrapper_missing_dev_export_blocks_delegation(powershell, deployment_repo, tmp_path, environment, missing):
    assert missing not in _OPTIONAL_TEMPLATE_DEFAULTS
    target = deployment_repo / "scripts" / PROTECTED[0]
    source = target.read_text()
    # Clear after any baseline assignment too, so this contract is branch-independent.
    assert source.count("New-Item -ItemType Directory") == 1
    source = source.replace("New-Item -ItemType Directory",
                            f"$env:{missing} = ''\nNew-Item -ItemType Directory", 1)
    target.write_text(source.replace('$ErrorActionPreference = "Stop"',
        "throw 'Unexpected protected deployment entry'\n$ErrorActionPreference = \"Stop\"", 1))
    result = run_wrapper(powershell, deployment_repo, tmp_path, profile(environment),
                         env_values(environment), validate=False, expect_failure=True)
    assert "Parallel service spec validation failed; nothing deployed." in result.stdout
    assert f"SPCS template contains unresolved environment variables: {missing}" in result.stderr
    assert "specs rendered" not in result.stdout
    assert "Unexpected protected deployment entry" not in result.stdout + result.stderr
    assert not (deployment_repo / "artifacts").exists()


@pytest.mark.parametrize("environment", ["DEV", "UAT"])
def test_wrapper_rejects_wrong_account_before_preparation(powershell, isolated_repo, tmp_path, environment):
    values = env_values(environment)
    values["SNOWFLAKE_ACCOUNT"] = env_values("UAT" if environment == "DEV" else "DEV")["SNOWFLAKE_ACCOUNT"]
    result = run_wrapper(powershell, isolated_repo, tmp_path, profile(environment), values, expect_failure=True)
    assert "nothing deployed" in result.stdout
    assert "specs rendered" not in result.stdout


@pytest.mark.parametrize("environment,index", [("DEV", 0), ("UAT", 1)])
def test_wrapper_calls_selected_protected_script_with_original_arguments(powershell, deployment_repo, tmp_path, environment, index):
    # Only temporary copies get a mock entry point. Preserve the real UAT
    # preparation AST and the DEV fixture's explicit export contract.
    output = tmp_path / "called.json"
    for name in PROTECTED:
        target = deployment_repo / "scripts" / name
        source = target.read_text()
        mock = f"""
@{{ name = '{name}'; envFile = $EnvFile; imageTag = $ImageTag; skipBuild = [bool]$SkipBuild; skipLogin = [bool]$SkipLogin; profile = $env:AUTOMAP_DEPLOY_PROFILE_FILE }} | ConvertTo-Json | Set-Content -LiteralPath '{output}'
return
"""
        source = source.replace('$ErrorActionPreference = "Stop"', mock + '\n$ErrorActionPreference = "Stop"', 1)
        target.write_text(source)
    run_wrapper(powershell, deployment_repo, tmp_path, profile(environment), env_values(environment), validate=False)
    called = json.loads(output.read_text(encoding="utf-8-sig"))
    assert called["name"] == PROTECTED[index]
    assert called["envFile"] == str(tmp_path / "existing profile.env")
    assert called["imageTag"] == "offline-test"
    assert called["skipBuild"] and called["skipLogin"]
    assert called["profile"] == str(tmp_path / "parallel.json")


@pytest.mark.parametrize("environment", ["DEV", "UAT"])
def test_wrapper_restores_after_deployment_failure(powershell, deployment_repo, tmp_path, environment):
    name = PROTECTED[0 if environment == "DEV" else 1]
    target = deployment_repo / "scripts" / name
    source = target.read_text()
    target.write_text(source.replace('$ErrorActionPreference = "Stop"',
        "throw 'Synthetic deployment failure'\n$ErrorActionPreference = \"Stop\"", 1))
    result = run_wrapper(powershell, deployment_repo, tmp_path, profile(environment),
                         env_values(environment), validate=False, expect_failure=True)
    assert "Synthetic deployment failure" in result.stdout


def test_wrapper_blocks_new_io_in_protected_preparation(powershell, isolated_repo, tmp_path):
    target = isolated_repo / "scripts" / PROTECTED[0]
    source = target.read_text()
    target.write_text(source.replace('$appName =', 'Write-Output "unapproved-command"\n$appName =', 1)
                     .replace('$appEnv =', 'Invoke-WebRequest "https://must-not-run.invalid"\n$appEnv =', 1))
    result = run_wrapper(powershell, isolated_repo, tmp_path, profile(), env_values(), expect_failure=True)
    assert "unapproved command" in result.stdout


@pytest.mark.parametrize("name", ["AUTOMAP_PARALLEL_TEST_AGENT", "AUTOMAP_PARALLEL_PERMIT_TABLE_FQN",
                                   "AUTOMAP_PARALLEL_ARCHIVE_TABLE_FQN", "AUTOMAP_PARALLEL_ACCOUNT_NAMESPACE",
                                   "AUTOMAP_PARALLEL_POOL_EPOCH", "AUTOMAP_PARALLEL_POOL_CAPACITY"])
def test_required_enabled_fields_cannot_be_omitted(tmp_path, name):
    document = profile()
    document["settings"].pop(name)
    with pytest.raises(ValueError):
        load_parallel_profile(write_profile(tmp_path, document), "DEV", env_values())


def test_wrong_profile_environment_and_duplicate_resources_rejected(tmp_path):
    document = profile("UAT")
    with pytest.raises(ValueError, match="environment mismatch"):
        load_parallel_profile(write_profile(tmp_path, document), "DEV", env_values())
    document = profile()
    document["settings"]["AUTOMAP_PARALLEL_ARCHIVE_TABLE_FQN"] = document["settings"]["AUTOMAP_PARALLEL_PERMIT_TABLE_FQN"]
    with pytest.raises(ValueError, match="distinct"):
        load_parallel_profile(write_profile(tmp_path, document), "DEV", env_values())
