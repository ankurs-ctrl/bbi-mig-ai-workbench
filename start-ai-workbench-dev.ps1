# ============================================================
# start-ai-workbench-dev.ps1
# Windows PowerShell equivalent of start-ai-workbench-dev.sh
# ============================================================

param(
    [string]$EnvFile = "",
    [string]$CaBundle = $env:REQUESTS_CA_BUNDLE
)

$ErrorActionPreference = "Stop"
$ProgressPreference    = "SilentlyContinue"  # suppress progress bars in CI/logs

$ROOT_DIR      = Split-Path -Parent $MyInvocation.MyCommand.Definition
$BACKEND_PORT  = "8000"
$FRONTEND_PORT = if ($env:FRONTEND_PORT) { $env:FRONTEND_PORT } else { "3000" }
$BACKEND_DEV_ORIGIN = "http://127.0.0.1:$BACKEND_PORT"
# Local Snowflake API snapshot cache (matches start-ai-workbench-dev.sh).
# Modes: off | auto | record | replay. Default auto for credit-friendly local UI work.
$DEV_SNAPSHOT_CACHE_MODE = if ($env:DEV_SNAPSHOT_CACHE_MODE) { $env:DEV_SNAPSHOT_CACHE_MODE } else { "auto" }
$DEV_SNAPSHOT_CACHE_DIR = if ($env:DEV_SNAPSHOT_CACHE_DIR) {
    $env:DEV_SNAPSHOT_CACHE_DIR
} else {
    Join-Path $ROOT_DIR ".dev-cache\snowflake-api"
}

$BACKEND_SERVICE_DIR = Join-Path $ROOT_DIR "services\sttm-builder"
$VENV_DIR            = Join-Path $BACKEND_SERVICE_DIR ".venv"
$USE_EXTERNAL_ENV    = -not [string]::IsNullOrWhiteSpace($EnvFile)
$ENV_FILE            = if ($USE_EXTERNAL_ENV) { (Resolve-Path -LiteralPath $EnvFile).Path } else { Join-Path $BACKEND_SERVICE_DIR ".env.local" }
$ENV_EXAMPLE         = Join-Path $BACKEND_SERVICE_DIR ".env.example"
$FRONTEND_DIR        = Join-Path $ROOT_DIR "frontend"

# ── helpers ──────────────────────────────────────────────────
function Log-Backend($msg)  { Write-Host "[sttm-backend] $msg" -ForegroundColor Cyan }
function Log-Frontend($msg) { Write-Host "[frontend]     $msg" -ForegroundColor Green }
function Die($msg)          { Write-Host "[ERROR] $msg" -ForegroundColor Red; exit 1 }

# Windows can allow overlapping listeners; never silently start a second backend.
function Assert-PortsAvailable {
    foreach ($port in @($BACKEND_PORT, $FRONTEND_PORT)) {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort ([int]$port) -ErrorAction SilentlyContinue)
        if ($listeners.Count -gt 0) {
            $owners = ($listeners.OwningProcess | Sort-Object -Unique) -join ", "
            Die "Port $port is already in use (PID $owners). Stop the existing dev server before starting another."
        }
    }
}

function Assert-Configuration {
    if (-not (Test-Path -LiteralPath $ENV_FILE)) {
        Die "No configured environment file at $ENV_FILE. Pass -EnvFile with your existing configured .env.local."
    }
    $templateAccount = Select-String -LiteralPath $ENV_FILE -Pattern '^\s*SNOWFLAKE_ACCOUNT\s*=\s*["'']?your_org-your_account["'']?\s*$'
    if ($templateAccount) {
        Die "The selected .env.local still contains template values. Pass -EnvFile with your configured environment file; no server was started."
    }
    if (-not [string]::IsNullOrWhiteSpace($CaBundle)) {
        if (-not (Test-Path -LiteralPath $CaBundle -PathType Leaf)) {
            Die "CA bundle does not exist: $CaBundle"
        }
        $script:CaBundle = (Resolve-Path -LiteralPath $CaBundle).Path
        Log-Backend "TLS verification uses CA bundle $CaBundle"
    }
}

# ── find python ──────────────────────────────────────────────
function Find-Python {
    $venvPy = Join-Path $VENV_DIR "Scripts\python.exe"
    if (Test-Path $venvPy) { return $venvPy }

    foreach ($cmd in @("python", "python3", "py")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) {
            # Skip the Windows Store stub (lives under WindowsApps)
            if ($found.Source -like "*WindowsApps*") { continue }
            return $found.Source
        }
    }
    return $null
}

# ── ensure .env.local ────────────────────────────────────────
function Ensure-EnvFile {
    if ($USE_EXTERNAL_ENV) {
        Log-Backend "Using existing configuration at $ENV_FILE (not modified)"
        return
    }
    if (-not (Test-Path $ENV_FILE)) {
        if (-not (Test-Path $ENV_EXAMPLE)) { Die "Could not find $ENV_EXAMPLE" }
        Copy-Item $ENV_EXAMPLE $ENV_FILE
        Log-Backend "Created $ENV_FILE from .env.example"
        Log-Backend "Update the Snowflake values in $ENV_FILE before using authenticated endpoints."
    } else {
        # Sync missing keys from .env.example into .env.local
        $existingKeys = (Get-Content $ENV_FILE) |
            Where-Object { $_ -match '^[A-Z0-9_]+=' } |
            ForEach-Object { ($_ -split '=')[0] }

        $additions = (Get-Content $ENV_EXAMPLE) |
            Where-Object { $_ -match '^[A-Z0-9_]+=' } |
            Where-Object { ($_ -split '=')[0] -notin $existingKeys }

        if ($additions) {
            Add-Content $ENV_FILE "`n# Added from .env.example by start-ai-workbench-dev.ps1"
            $additions | Add-Content $ENV_FILE
            Log-Backend "Updated $ENV_FILE with missing keys from .env.example"
        }
    }
}

# ── ensure venv ──────────────────────────────────────────────
function Ensure-Venv {
    $venvPy = Join-Path $VENV_DIR "Scripts\python.exe"
    if (Test-Path $venvPy) { return }

    $bootstrapPy = Find-Python
    if (-not $bootstrapPy) { Die "Python 3 is required but was not found. Install from https://www.python.org/downloads/" }

    Log-Backend "Creating virtual environment at $VENV_DIR"
    & $bootstrapPy -m venv $VENV_DIR
}

# ── install deps ─────────────────────────────────────────────
function Install-BackendDeps {
    $venvPy = Join-Path $VENV_DIR "Scripts\python.exe"
    $checkScript = "import fastapi, uvicorn, httpx, pydantic, pydantic_settings"
    $depsOk = $false
    try {
        $null = & $venvPy -c $checkScript 2>&1
        if ($LASTEXITCODE -eq 0) { $depsOk = $true }
    } catch { $depsOk = $false }

    if ($depsOk) {
        Log-Backend "Backend dependencies already available in $VENV_DIR"
        return
    }
    Log-Backend "Installing backend dependencies (this may take a few minutes)..."
    & $venvPy -m pip install --upgrade pip --quiet
    & $venvPy -m pip install -e $BACKEND_SERVICE_DIR
    if ($LASTEXITCODE -ne 0) { Die "pip install failed. Check the output above." }
}

# ── install frontend deps ─────────────────────────────────────
function Ensure-FrontendDeps {
    $nodeModules = Join-Path $FRONTEND_DIR "node_modules"
    if (-not (Test-Path $nodeModules)) {
        Log-Frontend "Installing frontend dependencies..."
        Push-Location $FRONTEND_DIR
        npm install
        Pop-Location
    }
}

# ── start backend ─────────────────────────────────────────────
function Start-Backend {
    $venvPy = Join-Path $VENV_DIR "Scripts\python.exe"
    Log-Backend "Starting STTM backend on http://127.0.0.1:$BACKEND_PORT"
    Log-Backend "Health check : http://127.0.0.1:$BACKEND_PORT/health"
    Log-Backend "Docs         : http://127.0.0.1:$BACKEND_PORT/docs"
    Log-Backend "Snapshot cache mode=$DEV_SNAPSHOT_CACHE_MODE dir=$DEV_SNAPSHOT_CACHE_DIR"
    Log-Backend "For local dev auth set LOCAL_DEV_AUTH_ENABLED=true in $ENV_FILE"

    if (-not (Test-Path $DEV_SNAPSHOT_CACHE_DIR)) {
        New-Item -ItemType Directory -Path $DEV_SNAPSHOT_CACHE_DIR -Force | Out-Null
    }

    $backendJob = Start-Job -ScriptBlock {
        param($serviceDir, $venvPy, $port, $cacheMode, $cacheDir, $corsOrigins, $envFile, $caBundle)
        Set-Location $serviceDir
        $env:APP_ENV = "local"
        $env:APP_NAME = "BBI AI Migration Workbench API"
        $env:APP_VERSION = "0.1.0"
        $env:PORT = "$port"
        $env:CORS_ALLOWED_ORIGINS = $corsOrigins
        $env:DEV_SNAPSHOT_CACHE_MODE = $cacheMode
        $env:DEV_SNAPSHOT_CACHE_DIR = $cacheDir
        if (-not [string]::IsNullOrWhiteSpace($caBundle)) {
            $env:REQUESTS_CA_BUNDLE = $caBundle
        }
        & $venvPy -m uvicorn app.main:app --app-dir $serviceDir --env-file $envFile --host 0.0.0.0 --port $port --reload --reload-dir $serviceDir
        if ($LASTEXITCODE -ne 0) { throw "Backend exited with code $LASTEXITCODE" }
    } -ArgumentList @(
        $BACKEND_SERVICE_DIR,
        $venvPy,
        $BACKEND_PORT,
        $DEV_SNAPSHOT_CACHE_MODE,
        $DEV_SNAPSHOT_CACHE_DIR,
        "http://127.0.0.1:$FRONTEND_PORT,http://localhost:$FRONTEND_PORT,http://127.0.0.1:8080,http://localhost:8080",
        $ENV_FILE,
        $CaBundle
    )

    return $backendJob
}

# ── start frontend ────────────────────────────────────────────
# Notes for Windows:
#   - Next.js 16 enables Turbopack by default. On low-RAM / Windows hosts the
#     Turbopack Rust binary can panic with "Out of memory: HashMap::Initialize"
#     which cascades into "Insufficient system resources (os error 1450)" and
#     "bash: fork: Resource temporarily unavailable". The `npm run dev` script
#     in frontend/package.json now passes `--webpack` to avoid that.
#   - We also raise Node's V8 heap via NODE_OPTIONS so HMR rebuilds have head room.
#   - To opt back in to Turbopack (if you have plenty of RAM) run
#     `npm run dev:turbo` directly from the frontend folder.
function Start-Frontend {
    Log-Frontend "Starting frontend on http://127.0.0.1:$FRONTEND_PORT"
    Log-Frontend "Using Webpack bundler (Turbopack disabled on Windows to avoid OOM)."

    $localAuthLine = Select-String -LiteralPath $ENV_FILE -Pattern '^\s*LOCAL_DEV_AUTH_ENABLED\s*=\s*true\s*$'
    $localDevAuth = if ($localAuthLine) { "true" } else { "false" }
    $frontendJob = Start-Job -ScriptBlock {
        param($frontendDir, $port, $backendOrigin, $localDevAuth)
        Set-Location $frontendDir
        $env:PORT                    = $port
        $env:BACKEND_DEV_ORIGIN      = $backendOrigin
        $env:NEXT_PUBLIC_BACKEND_DEV_ORIGIN = $backendOrigin
        $env:NEXT_PUBLIC_APP_ENV     = "local"
        $env:LOCAL_DEV_AUTH_ENABLED  = $localDevAuth
        $env:NEXT_TELEMETRY_DISABLED = "1"
        # Give Node enough heap for Webpack HMR rebuilds on Windows.
        if (-not $env:NODE_OPTIONS) {
            $env:NODE_OPTIONS = "--max-old-space-size=4096"
        }
        npm run dev -- --port $port
        if ($LASTEXITCODE -ne 0) { throw "Frontend exited with code $LASTEXITCODE" }
    } -ArgumentList $FRONTEND_DIR, $FRONTEND_PORT, $BACKEND_DEV_ORIGIN, $localDevAuth

    return $frontendJob
}

# ── main ──────────────────────────────────────────────────────
Write-Host "============================================" -ForegroundColor Yellow
Write-Host "  BBI AI Migration Workbench - Dev Server  " -ForegroundColor Yellow
Write-Host "============================================" -ForegroundColor Yellow
Write-Host "Checkout: $ROOT_DIR"
Write-Host "Branch: $(git -C $ROOT_DIR branch --show-current)"
Write-Host "Snowflake snapshot cache: $DEV_SNAPSHOT_CACHE_MODE" -ForegroundColor DarkYellow
Write-Host "  auto   = use cache, record misses from Snowflake" -ForegroundColor DarkGray
Write-Host "  replay = cache only (no Snowflake)" -ForegroundColor DarkGray
Write-Host "  record = force refresh from Snowflake" -ForegroundColor DarkGray
Write-Host "  Status: services/sttm-builder/.venv/Scripts/python.exe scripts/dev_snapshot_cache.py status" -ForegroundColor DarkGray
Write-Host ""

Assert-PortsAvailable
Assert-Configuration
Ensure-EnvFile
Ensure-Venv
Install-BackendDeps
Ensure-FrontendDeps

$backendJob  = Start-Backend
$frontendJob = Start-Frontend

Write-Host ""
Write-Host "Both servers are starting. Press Ctrl+C to stop." -ForegroundColor Yellow
Write-Host "  Backend  -> http://127.0.0.1:$BACKEND_PORT" -ForegroundColor Cyan
Write-Host "  Frontend -> http://127.0.0.1:$FRONTEND_PORT" -ForegroundColor Green
Write-Host ""

try {
    while ($true) {
        # Stream output from both jobs — use Continue so INFO/stderr lines don't crash the loop
        $ErrorActionPreference = "Continue"
        Receive-Job $backendJob  -ErrorAction Continue 2>&1 | ForEach-Object { Write-Host "[sttm-backend] $_" -ForegroundColor Cyan }
        Receive-Job $frontendJob -ErrorAction Continue 2>&1 | ForEach-Object { Write-Host "[frontend]     $_" -ForegroundColor Green }
        $ErrorActionPreference = "Stop"

        # Exit if either job died unexpectedly
        if ($backendJob.State -in @("Failed", "Completed", "Stopped")) { Write-Host "[ERROR] Backend job exited ($($backendJob.State))." -ForegroundColor Red; break }
        if ($frontendJob.State -in @("Failed", "Completed", "Stopped")) { Write-Host "[ERROR] Frontend job exited ($($frontendJob.State))." -ForegroundColor Red; break }

        Start-Sleep -Milliseconds 500
    }
} finally {
    $ErrorActionPreference = "Continue"
    Write-Host "`nShutting down..." -ForegroundColor Yellow
    Stop-Job  $backendJob, $frontendJob  -ErrorAction SilentlyContinue
    Remove-Job $backendJob, $frontendJob -ErrorAction SilentlyContinue
    Write-Host "Done." -ForegroundColor Yellow
}
