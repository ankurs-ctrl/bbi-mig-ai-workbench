param([switch]$SharedDevBashOnly)

$ErrorActionPreference = "Stop"
if (-not $SharedDevBashOnly) {
$launcher = Join-Path (Split-Path -Parent $PSScriptRoot) "start-ai-workbench-dev.ps1"
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($launcher, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw "Launcher syntax errors: $parseErrors" }
foreach ($name in @("Assert-PortsAvailable", "Assert-Configuration")) {
    $definition = $ast.Find({ param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    . ([scriptblock]::Create($definition.Extent.Text))
}

# Run actual preflight functions with isolated OS/configuration boundaries.
function Die($message) { throw $message }
function Log-Backend($message) { $script:lastLog = $message }
function Get-NetTCPConnection { param($State, $LocalPort, $ErrorAction) $script:listeners }
function Test-Path { param($LiteralPath, $PathType) $script:pathExists }
function Select-String { param($LiteralPath, $Pattern) $script:templateAccount }
function Resolve-Path { param($LiteralPath) [pscustomobject]@{ Path = $LiteralPath } }
function Expect-Failure($action, $message) {
    $caught = $null
    try { & $action } catch { $caught = $_.Exception.Message }
    if (-not $caught -or $caught -notlike "*$message*") { throw "Expected '$message', got '$caught'" }
}

$BACKEND_PORT = "8000"
$FRONTEND_PORT = "3000"
$ENV_FILE = "configured.env"
$CaBundle = ""
$listeners = @([pscustomobject]@{ OwningProcess = 1234 })
Expect-Failure { Assert-PortsAvailable } "Port 8000 is already in use"
$listeners = @()
Assert-PortsAvailable
$pathExists = $false
Expect-Failure { Assert-Configuration } "No configured environment file"
$pathExists = $true
$templateAccount = "your_org-your_account"
Expect-Failure { Assert-Configuration } "template values"
$templateAccount = $null
Assert-Configuration
$CaBundle = "trusted-ca.pem"
Assert-Configuration
if ($lastLog -notlike "*trusted-ca.pem*") { throw "CA selection must be visible" }
Write-Output "Launcher syntax and occupied-port, missing/template environment, and explicit CA checks passed."
}

if ($SharedDevBashOnly) {
    $repoRoot = Split-Path -Parent $PSScriptRoot
    $python = Join-Path $repoRoot "services/sttm-builder/.venv/Scripts/python.exe"
    $bash = Join-Path $env:LOCALAPPDATA "Programs/Git/bin/bash.exe"
    if (-not (Microsoft.PowerShell.Management\Test-Path -LiteralPath $bash)) {
        $bash = Join-Path $env:ProgramFiles "Git/bin/bash.exe"
    }
    $checks = @'
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

root, bash = Path(sys.argv[1]), sys.argv[2]
backend = root / 'scripts/start_sttm_backend_local.sh'
parent = root / 'start-ai-workbench-dev.sh'
ack = 'deployed-matching-code-and-shared-queue-accepted'
count = 0

def posix(path):
    path = Path(path).resolve().as_posix()
    return '/' + path[0].lower() + path[2:] if path[1:2] == ':' else path

# Real Bash functions and dotenv target validation; no app imports or servers.
# Replace only the startup boundary when exercising post-preflight exports.
backend_text = backend.read_text()
assert backend_text.rstrip().endswith('main "$@"')
probe = backend_text.rsplit('main "$@"', 1)[0].replace(
    'ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"', 'ROOT_DIR="' + posix(root) + '"') + '''
ensure_venv() { :; }
install_deps() { :; }
start_backend() {
  "$(venv_python_path)" -c 'import json,os; print("EFFECTIVE=" + json.dumps({key:os.environ.get(key) for key in "APP_ENV AUTH_MODE LOCAL_DEV_AUTH_ENABLED LOCAL_DEV_BYPASS_METADATA SNOWFLAKE_AUTHENTICATOR SPCS_EXECUTE_AS_CALLER_ENABLED MIGRATION_AGENT_ENABLED MIGRATION_AGENT_WORKER_ID HOST RELOAD COCO_ENABLED DEV_SNAPSHOT_CACHE_MODE".split()}))'
}
main "$@"
'''
clean = {key: value for key, value in os.environ.items() if not key.startswith(
    ('SNOWFLAKE_', 'LOCAL_DEV_', 'SAFE_LOCAL_', 'STTM_', 'MIGRATION_', 'AUTH_', 'APP_', 'SPCS_', 'COCO_', 'DEV_SNAPSHOT_', 'HOST', 'RELOAD', 'PORT'))}

def run(script, extra, *, capture=False, envfile=None):
    env = {**clean, 'SAFE_LOCAL_STARTUP': 'true', 'STTM_PREFLIGHT_ONLY': 'true', **extra}
    args = [bash, '-s', '--'] if capture else [bash, posix(script)]
    if envfile is not None:
        args += ['--env-file', posix(envfile)]
    result = subprocess.run(args, input=probe if capture else None, env=env, capture_output=True, text=True, timeout=30)
    return result.returncode, result.stdout + result.stderr

def check(condition, label):
    global count
    if not condition:
        raise AssertionError(label)
    count += 1

for script in (backend, parent):
    check(subprocess.run([bash, '-n', posix(script)], capture_output=True).returncode == 0, 'Bash syntax')

with tempfile.TemporaryDirectory(prefix='shared-dev-launcher-') as directory:
    config = Path(directory) / 'fixture.env'
    config.write_text('''SNOWFLAKE_ACCOUNT=MHSUEJT-GD01711
SNOWFLAKE_DATABASE=FFP_HDP_DLAB_DB_DEV
SNOWFLAKE_SCHEMA=SCH_STTM_METADATA
SNOWFLAKE_USER=fixture_user
SNOWFLAKE_WAREHOUSE=fixture_warehouse
AUTH_MODE=custom_oauth
LOCAL_DEV_AUTH_ENABLED=false
LOCAL_DEV_BYPASS_METADATA=true
SNOWFLAKE_AUTHENTICATOR=password
SPCS_EXECUTE_AS_CALLER_ENABLED=false
MIGRATION_AGENT_ENABLED=false
MIGRATION_AGENT_WORKER_ID=remote-fixture
HOST=0.0.0.0
RELOAD=true
COCO_ENABLED=true
DEV_SNAPSHOT_CACHE_MODE=auto
SAFE_LOCAL_SHARED_DEV_ACK=deployed-matching-code-and-shared-queue-accepted
SAFE_LOCAL_PAT_MODE=true
''')
    original = config.read_bytes()
    for script in (backend, parent):
        code, output = run(script, {}, envfile=config)
        check(code != 0 and 'Missing required OAuth settings' in output, 'Env-file acknowledgement must not enable shared DEV')
        code, output = run(script, {'SAFE_LOCAL_SHARED_DEV_ACK': 'true'}, envfile=config)
        check(code != 0 and 'explicit deployment/shared-queue acknowledgement' in output, 'Reject incomplete acknowledgement')
        code, output = run(script, {'SAFE_LOCAL_STARTUP': 'false', 'SAFE_LOCAL_SHARED_DEV_ACK': ack}, envfile=config)
        check(code != 0 and 'requires SAFE_LOCAL_STARTUP=true' in output, 'Reject acknowledgement outside safe mode')
        code, output = run(script, {'SAFE_LOCAL_STARTUP': 'yes'}, envfile=config)
        check(code != 0 and 'must be true or false' in output, 'Reject invalid safe flag')
        code, output = run(script, {'SAFE_LOCAL_SHARED_DEV_ACK': ack})
        check(code != 0 and 'requires' in output, 'External env required')
        for key in ('SNOWFLAKE_ACCOUNT', 'SNOWFLAKE_DATABASE', 'SNOWFLAKE_SCHEMA'):
            code, output = run(script, {'SAFE_LOCAL_SHARED_DEV_ACK': ack, key: 'WRONG_TARGET'}, envfile=config)
            check(code != 0 and 'not the approved DEV' in output, 'Effective target guard: ' + key)

    expected = dict(APP_ENV='local', AUTH_MODE='ingress_headers', LOCAL_DEV_AUTH_ENABLED='true',
        LOCAL_DEV_BYPASS_METADATA='false', SNOWFLAKE_AUTHENTICATOR='externalbrowser',
        SPCS_EXECUTE_AS_CALLER_ENABLED='true', MIGRATION_AGENT_ENABLED='true',
        MIGRATION_AGENT_WORKER_ID='local-dev', HOST='127.0.0.1', RELOAD='false',
        COCO_ENABLED='false', DEV_SNAPSHOT_CACHE_MODE='off')
    code, output = run(backend, {'SAFE_LOCAL_SHARED_DEV_ACK': ack, 'STTM_PREFLIGHT_ONLY': 'false',
        'LOCAL_DEV_BYPASS_METADATA': 'true', 'AUTH_MODE': 'custom_oauth', 'MIGRATION_AGENT_ENABLED': 'false'},
        capture=True, envfile=config)
    effective = next((line[len('EFFECTIVE='):] for line in output.splitlines() if line.startswith('EFFECTIVE=')), '{}')
    check(code == 0 and json.loads(effective) == expected, 'Shared DEV effective exports override file and conflicting runtime settings: ' + output)
    check('Remote workers may claim runs' in output and 'Deep enabled' in output and 'Deep submissions and worker disabled' not in output,
          'Shared worker attribution warning and truthful mode')

    # Only synthetic credentials; real configuration is never opened by these tests.
    pat_config = Path(directory) / 'pat-fixture.env'
    pat_config.write_bytes(original + b'SNOWFLAKE_ROLE=fixture_role\nSNOWFLAKE_PASSWORD=synthetic-test-only\n')
    pat_original = pat_config.read_bytes()
    for script in (backend, parent):
        code, output = run(script, {'SAFE_LOCAL_PAT_MODE': 'yes'}, envfile=pat_config)
        check(code != 0 and 'must be true or false' in output, 'Invalid PAT flag refused')
        code, output = run(script, {'SAFE_LOCAL_PAT_MODE': 'true'}, envfile=pat_config)
        check(code != 0 and 'PAT mode requires safe shared DEV' in output, 'PAT requires shared DEV acknowledgement')
        code, output = run(script, {'SAFE_LOCAL_PAT_MODE': 'true', 'SAFE_LOCAL_STARTUP': 'false'}, envfile=pat_config)
        check(code != 0 and 'PAT mode requires safe shared DEV' in output, 'PAT forbidden outside safe mode')
        pat_env = {'SAFE_LOCAL_PAT_MODE': 'true', 'SAFE_LOCAL_SHARED_DEV_ACK': ack}
        code, output = run(script, pat_env, envfile=config)
        check(code != 0 and 'PAT mode requires nonempty' in output, 'Missing PAT/role refused without SSO')
        for key in ('SNOWFLAKE_PASSWORD', 'SNOWFLAKE_ROLE', 'SNOWFLAKE_USER'):
            code, output = run(script, {**pat_env, key: '   '}, envfile=pat_config)
            check(code != 0 and 'PAT mode requires nonempty' in output, 'Blank PAT identity refused: ' + key)
        code, output = run(script, {**pat_env, 'SNOWFLAKE_ACCOUNT': 'WRONG_TARGET'}, envfile=pat_config)
        check(code != 0 and 'not the approved DEV' in output, 'PAT preserves approved target guard')
        code, output = run(script, pat_env, envfile=pat_config)
        check((code == 0 or 'Required loopback port is unavailable' in output)
              and 'Explicit PAT mode; no SSO fallback' in output and 'Interactive browser SSO required' not in output
              and 'Starting backend' not in output and 'Starting STTM' not in output
              and 'Starting frontend' not in output, 'PAT preflight validates without starting applications')
        check('synthetic-test-only' not in output, 'PAT credential not logged')

    code, output = run(backend, {'SAFE_LOCAL_SHARED_DEV_ACK': ack, 'SAFE_LOCAL_PAT_MODE': 'true',
        'STTM_PREFLIGHT_ONLY': 'false', 'SNOWFLAKE_AUTHENTICATOR': 'externalbrowser',
        'LOCAL_DEV_BYPASS_METADATA': 'true'}, capture=True, envfile=pat_config)
    effective = next((line[len('EFFECTIVE='):] for line in output.splitlines() if line.startswith('EFFECTIVE=')), '{}')
    check(code == 0 and json.loads(effective) == {**expected, 'SNOWFLAKE_AUTHENTICATOR': 'PROGRAMMATIC_ACCESS_TOKEN'},
          'PAT runtime override retains every shared DEV safety export')
    for override in ({}, {'SAFE_LOCAL_PAT_MODE': 'false'}):
        code, output = run(backend, {'SAFE_LOCAL_SHARED_DEV_ACK': ack, 'STTM_PREFLIGHT_ONLY': 'false',
            'SNOWFLAKE_AUTHENTICATOR': 'PROGRAMMATIC_ACCESS_TOKEN', **override}, capture=True, envfile=pat_config)
        effective = next((line[len('EFFECTIVE='):] for line in output.splitlines() if line.startswith('EFFECTIVE=')), '{}')
        check(code == 0 and json.loads(effective) == expected, 'Default/false mode keeps SSO despite file PAT flag and runtime authenticator')
    check(pat_config.read_bytes() == pat_original, 'PAT fixture bytes preserved')

    code, output = run(backend, {'STTM_PREFLIGHT_ONLY': 'false', 'AUTH_MODE': 'ingress_headers',
        'LOCAL_DEV_AUTH_ENABLED': 'true', 'SNOWFLAKE_AUTHENTICATOR': 'externalbrowser'}, capture=True, envfile=config)
    effective = next((line[len('EFFECTIVE='):] for line in output.splitlines() if line.startswith('EFFECTIVE=')), '{}')
    check(code == 0 and json.loads(effective).get('MIGRATION_AGENT_ENABLED') == 'false', 'Safe mode without acknowledgement remains Deep OFF')

    code, output = run(backend, {'SAFE_LOCAL_SHARED_DEV_ACK': ack, 'SNOWFLAKE_USER': ''}, envfile=config)
    check(code != 0 and 'SNOWFLAKE_USER' in output, 'Missing real-user configuration refused')
    code, output = run(backend, {'SAFE_LOCAL_SHARED_DEV_ACK': ack}, envfile=config)
    check(code == 0 and 'Interactive browser SSO required' in output and 'Starting STTM' not in output, 'Backend preflight never launches')
    code, output = run(parent, {'SAFE_LOCAL_SHARED_DEV_ACK': ack}, envfile=config)
    check((code == 0 or 'Required loopback port is unavailable' in output) and 'Starting frontend' not in output
          and 'Starting backend' not in output and 'Stopping existing' not in output, 'Parent preflight never launches or kills')

    with socket.socket() as occupied:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            occupied.bind(('127.0.0.1', 8000))
        except OSError:
            occupied.bind(('127.0.0.1', 0))
        occupied.listen()
        code, output = run(parent, {'SAFE_LOCAL_SHARED_DEV_ACK': ack}, envfile=config)
        check(code != 0 and 'no existing process was stopped' in output, 'Occupied backend port fails closed')
        check(occupied.getsockname()[1] > 0, 'Owned socket survives preflight')
    check(config.read_bytes() == original, 'External fixture bytes preserved')

# Verify the actual start boundary retains process-first loading and safe worker gate.
check('load_dotenv(sys.argv[1],override=False)' in backend_text, 'Worker dotenv must preserve approved runtime flags')
check('"${SAFE_LOCAL_STARTUP}" == "true" && -z "${SAFE_LOCAL_SHARED_DEV_ACK}"' in backend_text,
      'Acknowledged safe mode must start durable worker')
print(f'Shared DEV Bash launcher: {count} focused checks passed; no applications or Snowflake connections started.')
'@
    $checks | & $python - $repoRoot $bash
    if ($LASTEXITCODE -ne 0) { throw "Shared DEV Bash launcher checks failed." }
}