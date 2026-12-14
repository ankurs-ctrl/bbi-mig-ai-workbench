"""Offline platform regressions executed by Windows PowerShell 5.1.

All executable paths are exact-path aliases to recording functions. The copied
scripts see only synthetic files, an empty PATH, and fake CLI/key material.
Non-Windows cases simulate OS detection; they are not native POSIX execution.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[5]
POWERSHELL = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(
    os.name != "nt" or not POWERSHELL, reason="Requires Windows PowerShell 5.1"
)


def run_stubbed(tmp_path, script_name, body, platform):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts" / script_name, scripts / script_name)
    if script_name != "bootstrap_client_spcs_tools.ps1":
        (scripts / "bootstrap_client_spcs_tools.ps1").write_text(
            "throw 'Unexpected bootstrap invocation'", encoding="utf-8"
        )
    harness = tmp_path / "harness.ps1"
    harness.write_text(
        r'''
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {
    throw 'These regression tests require Windows PowerShell 5.1'
}
if (Get-Variable IsWindows -ErrorAction SilentlyContinue) {
    throw 'Regression must run without the IsWindows automatic variable'
}
$env:PATH = ''
$root = $PSScriptRoot
$venv = Join-Path $root '.client-tools-venv'
$global:offlineCalls = New-Object System.Collections.ArrayList
function Record-Call {
    param([string]$Name, $Arguments)
    [void]$global:offlineCalls.Add(@{name=$Name; arguments=@($Arguments)})
}
function docker { throw 'Docker must not be invoked' }
function chmod { Record-Call 'chmod' $args }
function Invoke-SnowStub {
    Record-Call $global:invokedStubPath $args
    $global:LASTEXITCODE = 0
}
function Add-StubFile {
    param([string]$Path, [string]$Function)
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Path) | Out-Null
    New-Item -ItemType File -Force -Path $Path | Out-Null
    $stubName = 'OfflineStub' + [guid]::NewGuid().ToString('N')
    $stubPath = $Path
    $handler = $Function
    Set-Item -Path "Function:global:$stubName" -Value ({
        $global:invokedStubPath = $stubPath
        & $handler @args
    }.GetNewClosure())
    Set-Alias -Name $Path -Value $stubName -Scope Global
}
'''
        + body
        + r'''
$result = @{calls=@($global:offlineCalls); version=$PSVersionTable.PSVersion.ToString()}
[System.IO.File]::WriteAllText((Join-Path $root 'result.json'), ($result | ConvertTo-Json -Depth 8))
''',
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.pop("OS", None)
    if platform is not None:
        env["OS"] = platform
    env.pop("PKCS8_KEY_CONTENT", None)
    env.pop("KEY_PASSPHRASE", None)
    env.pop("PRIVATE_KEY_PASSPHRASE", None)
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads((tmp_path / "result.json").read_text(encoding="utf-8")), result.stdout


@pytest.mark.parametrize("platform", ["Windows_NT", "Linux", None])
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("snow_name", ["snow.exe", "snow.cmd", "snow"])
def test_bootstrap_existing_and_new_virtualenv(tmp_path, platform, existing, snow_name):
    windows = platform == "Windows_NT"
    directory = "Scripts" if windows else "bin"
    python_name = "python.exe" if windows else "python"
    cli_name = snow_name if windows else "snow"
    body = f"""
$expectedPython = Join-Path $venv '{directory}/{python_name}'
$expectedSnow = Join-Path $venv '{directory}/{cli_name}'
""" + r'''
function New-FakeVenv {
    Add-StubFile $expectedPython 'Invoke-PythonStub'
    Add-StubFile $expectedSnow 'Invoke-SnowStub'
}
function Invoke-PythonStub {
    Record-Call $global:invokedStubPath $args
    if ($args.Count -ge 2 -and $args[0] -eq '-m' -and $args[1] -eq 'venv') {
        New-FakeVenv
    }
    if ($args.Count -ge 2 -and $args[1] -eq 'pip') {
        if ($global:invokedStubPath -ne $expectedPython -or -not (Test-Path $expectedPython)) {
            throw 'pip did not use the actual platform virtualenv interpreter'
        }
    }
    $global:LASTEXITCODE = 0
}
$basePython = Join-Path $root 'base-python.exe'
Add-StubFile $basePython 'Invoke-PythonStub'
''' + ("New-FakeVenv\n" if existing else "") + r'''
# Opposite-platform CLI decoy must never be preferred.
$decoy = if ($env:OS -eq 'Windows_NT') { 'bin/snow' } else { 'Scripts/snow.exe' }
# For new venv tests, create the decoy only after the creation branch has run.
if (Test-Path $venv) { Add-StubFile (Join-Path $venv $decoy) 'Invoke-SnowStub' }
& (Join-Path $root 'scripts/bootstrap_client_spcs_tools.ps1') -PythonExe $basePython -SnowflakeCliVersion '3.99.0'
'''
    result, output = run_stubbed(tmp_path, "bootstrap_client_spcs_tools.ps1", body, platform)
    calls = result["calls"]
    assert result["version"].startswith("5.1.")
    assert calls[0]["arguments"] == ["-"]
    creates = [call for call in calls if call["arguments"][:2] == ["-m", "venv"]]
    assert len(creates) == (0 if existing else 1)
    pip_calls = [call for call in calls if call["arguments"][:2] == ["-m", "pip"]]
    assert len(pip_calls) == 2
    assert all(Path(call["name"]) == tmp_path / ".client-tools-venv" / directory / python_name for call in pip_calls)
    assert pip_calls[-1]["arguments"][-1] == "snowflake-cli==3.99.0"
    assert Path(calls[-1]["name"]) == tmp_path / ".client-tools-venv" / directory / cli_name
    assert calls[-1]["arguments"] == ["--version"]
    assert ("Reusing tools virtualenv" if existing else "Creating tools virtualenv") in output


@pytest.mark.parametrize("platform", ["Windows_NT", "Linux", None])
def test_bootstrap_missing_cli_reports_platform_directory(tmp_path, platform):
    directory = "Scripts" if platform == "Windows_NT" else "bin"
    python_name = "python.exe" if platform == "Windows_NT" else "python"
    body = f"$expectedPython = Join-Path $venv '{directory}/{python_name}'\n" + r'''
function Invoke-PythonStub { $global:LASTEXITCODE = 0 }
Add-StubFile $expectedPython 'Invoke-PythonStub'
$basePython = Join-Path $root 'base-python.exe'
Add-StubFile $basePython 'Invoke-PythonStub'
$failure = ''
try {
    & (Join-Path $root 'scripts/bootstrap_client_spcs_tools.ps1') -PythonExe $basePython
} catch { $failure = $_.Exception.Message }
if (-not $failure.Contains("without a runnable 'snow' command under $(Split-Path -Parent $expectedPython)")) {
    throw "Wrong missing CLI diagnostic: $failure"
}
if (-not $failure.Contains([System.IO.Path]::GetFileName($expectedPython))) {
    throw 'Diagnostic did not list the actual virtualenv files'
}
'''
    run_stubbed(tmp_path, "bootstrap_client_spcs_tools.ps1", body, platform)


@pytest.mark.parametrize("platform", ["Windows_NT", "Linux", None])
@pytest.mark.parametrize("recreate", [False, True])
def test_configure_cli_path_and_platform_permissions(tmp_path, platform, recreate):
    windows = platform == "Windows_NT"
    relative = "Scripts/snow.exe" if windows else "bin/snow"
    env_file = tmp_path / "synthetic.env"
    env_file.write_text("\n".join(f"SNOWFLAKE_{key}=synthetic" for key in (
        "CONNECTION", "ACCOUNT", "USER", "ROLE", "WAREHOUSE", "DATABASE"
    )), encoding="utf-8")
    body = f"$expectedSnow = Join-Path $venv '{relative}'\n" + r'''
Add-StubFile $expectedSnow 'Invoke-SnowStub'
$env:PKCS8_KEY_CONTENT = 'synthetic-not-a-private-key'
$env:KEY_PASSPHRASE = 'synthetic-not-a-passphrase'
& (Join-Path $root 'scripts/configure_client_snow_connection.ps1') -EnvFile (Join-Path $root 'synthetic.env')
'''.rstrip() + (" -ForceRecreate\n" if recreate else "\n")
    result, _ = run_stubbed(tmp_path, "configure_client_snow_connection.ps1", body, platform)
    calls = result["calls"]
    snow_calls = [call for call in calls if call["name"] != "chmod"]
    assert all(Path(call["name"]) == tmp_path / ".client-tools-venv" / relative for call in snow_calls)
    assert len(snow_calls) == (4 if recreate else 1)
    chmod_calls = [call for call in calls if call["name"] == "chmod"]
    assert len(chmod_calls) == (1 if recreate and not windows else 0)
    if chmod_calls:
        assert chmod_calls[0]["arguments"][0] == 600
    assert (tmp_path / ".secrets/client_rsa_pkcs8.p8").exists() == recreate
