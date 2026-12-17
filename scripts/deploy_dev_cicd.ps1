[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$EnvFile,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$')][string]$ImageTag,
    [switch]$Deploy,
    [string]$BaselineDirectory
)

$ErrorActionPreference = 'Stop'
$RootDir = Split-Path -Parent $PSScriptRoot
$Deployer = Join-Path $PSScriptRoot 'deploy_spcs_client_snow_single_service.ps1'
$Guard = Join-Path $PSScriptRoot 'dev_cicd_guard.py'
$RenderScript = Join-Path $PSScriptRoot 'render_spcs_spec.py'
$PythonExe = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$EnvFile = (Resolve-Path -LiteralPath $EnvFile).ProviderPath
$BeforeEnvironment = [System.Environment]::GetEnvironmentVariables('Process')
$TemporaryDirectory = $null

function Get-DevConfigurationSlice {
    param($Statements, [string]$Start, [string]$End)
    $starts = @($Statements | Where-Object { $_.Extent.Text.StartsWith($Start) })
    $ends = @($Statements | Where-Object { $_.Extent.Text.StartsWith($End) })
    if ($starts.Count -ne 1 -or $ends.Count -ne 1 -or $starts[0].Extent.StartOffset -ge $ends[0].Extent.StartOffset) {
        throw 'Protected deployer preparation layout changed; review required.'
    }
    $selected = @($Statements | Where-Object {
        $_.Extent.StartOffset -ge $starts[0].Extent.StartOffset -and $_.Extent.StartOffset -lt $ends[0].Extent.StartOffset
    })
    foreach ($statement in $selected) {
        foreach ($command in $statement.FindAll({ param($node) $node -is [System.Management.Automation.Language.CommandAst] }, $true)) {
            $crmAssignment = $command.Extent.Text -ceq 'Set-Item -Path "Env:$name" -Value $cfg[$name]'
            if ($command.GetCommandName() -notin @('Join-Path', 'Test-Path', 'Get-FileHash', 'Convert-ToDnsLabel') -and -not $crmAssignment) {
                throw 'Unapproved command in offline configuration slice.'
            }
        }
    }
    return [scriptblock]::Create(($selected | ForEach-Object { $_.Extent.Text }) -join "`n")
}

try {
    # Validate before parsing/executing even the protected pure preparation slice.
    & $PythonExe $Guard --env-file $EnvFile
    if ($LASTEXITCODE -ne 0) { throw 'DEV configuration validation failed.' }
    $cfg = @{}
    foreach ($line in [System.IO.File]::ReadAllLines($EnvFile)) {
        if ($line -match '^([A-Z][A-Z0-9_]*)=(.*)$') { $cfg[$matches[1]] = $matches[2] }
    }
    # Clear all application/deployment overrides, including flags absent from templates.
    # Preserve only the explicit CI key inputs, never a local Snowflake credential.
    foreach ($key in @([System.Environment]::GetEnvironmentVariables('Process').Keys)) {
        if ($key -match '^(MIGRATION_AGENT_|ASSISTANT_|SNOWFLAKE_|AUTOMAP_|AUTO_MAPPING_|AUTO_MAP_|PUBLICATION_|FIR_|AGENT_|CRM_|AUTH_|SPCS_|COCO_|APP_|PREPARED_|PERF_|BACKEND_|TABLE_SELECTION_|STTM_|LEARNING_|PREPARE_|AUTOSAVE_|CONTEXT_|TARGET_|RELATIONSHIP_|LOW_CONFIDENCE_|CONVERSATION_|DURABLE_|INSTALL_CORTEX_|APPLY_CALLER_|USERS_TABLE$|CORS_)') {
            [System.Environment]::SetEnvironmentVariable($key, $null, 'Process')
        }
    }
    foreach ($key in $cfg.Keys) { [System.Environment]::SetEnvironmentVariable($key, $cfg[$key], 'Process') }
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($Deployer, [ref]$tokens, [ref]$parseErrors)
    if ($parseErrors.Count) { throw 'Protected deployer parse failed.' }
    $statements = @($ast.EndBlock.Statements)
    $helper = @($statements | Where-Object {
        $_ -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $_.Name -eq 'Convert-ToDnsLabel'
    })
    if ($helper.Count -ne 1) { throw 'Protected DNS helper missing.' }
    . ([scriptblock]::Create($helper[0].Extent.Text))
    $deployAutomap = $true
    . (Get-DevConfigurationSlice $statements '$appName =' 'if (-not (Get-Command docker')
    . (Get-DevConfigurationSlice $statements '$env:SNOWFLAKE_DATABASE_LOWER =' 'function Build-AndPushImage')
    $TemporaryDirectory = Join-Path ([System.IO.Path]::GetTempPath()) ('dev-cicd-' + [guid]::NewGuid().ToString('N'))
    [System.IO.Directory]::CreateDirectory($TemporaryDirectory) | Out-Null
    foreach ($kind in @('webapp', 'automap-worker')) {
        $template = Join-Path $RootDir "infra/snowflake/service-specs/$kind.yaml.tmpl"
        $output = Join-Path $TemporaryDirectory "$kind.$ImageTag.yaml"
        & $PythonExe $RenderScript --template $template --output $output --runtime-env-file $EnvFile
        if ($LASTEXITCODE -ne 0) { throw "DEV $kind render failed." }
    }
    $baselineArguments = @()
    if ($BaselineDirectory) {
        if ($Deploy) { throw 'Cached evidence is offline only; deployment always requires fresh live reads.' }
        $baselineArguments = @('--baseline-dir', (Resolve-Path -LiteralPath $BaselineDirectory).ProviderPath)
    }
    & $PythonExe $Guard --env-file $EnvFile --spec-dir $TemporaryDirectory --image-tag $ImageTag @baselineArguments
    if ($LASTEXITCODE -ne 0) { throw 'Rendered DEV spec validation failed.' }
    Write-Host 'Both DEV specs rendered and validated before any Snowflake operation.'

    if ($Deploy) {
        & $PythonExe $Guard --env-file $EnvFile --check-branch
        if ($LASTEXITCODE -ne 0) { throw 'DEV branch gate failed.' }
        if ([string]::IsNullOrWhiteSpace($env:PKCS8_KEY_CONTENT) -or [string]::IsNullOrWhiteSpace($env:KEY_PASSPHRASE)) {
            throw 'Both NON_PROD key-pair secrets are required.'
        }
        & (Join-Path $PSScriptRoot 'configure_client_snow_connection.ps1') -EnvFile $EnvFile -ForceRecreate
        if (-not $? -or $LASTEXITCODE -ne 0) { throw 'DEV connection configuration failed.' }
        # The existing configurator/deployer use a named connection. All new reads
        # use -x with the same scoped identity and ephemeral key, not saved defaults.
        $env:SNOWFLAKE_PRIVATE_KEY_FILE = Join-Path $RootDir '.secrets/client_rsa_pkcs8.p8'
        if (-not (Test-Path -LiteralPath $env:SNOWFLAKE_PRIVATE_KEY_FILE)) { throw 'CI key was not configured.' }
        $env:PRIVATE_KEY_PASSPHRASE = $env:KEY_PASSPHRASE
        $SnowExe = Join-Path $RootDir '.client-tools-venv/bin/snow'
        & $PythonExe $Guard --env-file $EnvFile --spec-dir $TemporaryDirectory --image-tag $ImageTag --live-preflight --snow $SnowExe
        if ($LASTEXITCODE -ne 0) { throw 'Live DEV baseline/prerequisites unavailable or mismatched; nothing provisioned.' }
        # Separate invocation scopes preserve the existing wrappers' RootDir/EnvFile.
        & (Join-Path $PSScriptRoot 'bootstrap_sttm_metadata_infra.ps1') -EnvFile $EnvFile
        if (-not $? -or $LASTEXITCODE -ne 0) { throw 'DEV metadata bootstrap failed.' }
        & $Deployer -EnvFile $EnvFile -ImageTag $ImageTag
        if (-not $? -or $LASTEXITCODE -ne 0) { throw 'DEV deployment failed.' }
        $actualSpecs = Join-Path $RootDir 'artifacts/client-spcs-single-service'
        & $PythonExe $Guard --env-file $EnvFile --spec-dir $actualSpecs --image-tag $ImageTag
        if ($LASTEXITCODE -ne 0) { throw 'Actual DEV deployment specs failed validation.' }
        & $PythonExe $Guard --env-file $EnvFile --wait-ready --image-tag $ImageTag --snow $SnowExe
        if ($LASTEXITCODE -ne 0) { throw 'Both DEV services did not reach new-image READY.' }
    }
} finally {
    if ($TemporaryDirectory -and (Test-Path -LiteralPath $TemporaryDirectory)) {
        Remove-Item -LiteralPath $TemporaryDirectory -Recurse -Force
    }
    foreach ($key in @([System.Environment]::GetEnvironmentVariables('Process').Keys)) {
        if (-not $BeforeEnvironment.Contains($key)) { [System.Environment]::SetEnvironmentVariable($key, $null, 'Process') }
    }
    foreach ($key in $BeforeEnvironment.Keys) {
        [System.Environment]::SetEnvironmentVariable($key, $BeforeEnvironment[$key], 'Process')
    }
}
