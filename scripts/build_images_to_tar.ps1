# Script to build Docker images and save as tar files for transfer to another machine
# Co-authored with CoCo 

param(
    [string]$ImageTag = "",
    [string]$OutputDir = ".\artifacts\docker-images"

) 
$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot 

if (-not $ImageTag) {

    try {

        $ImageTag = (git -C $RootDir rev-parse --short HEAD).Trim()

    } catch {

        $ImageTag = Get-Date -Format "yyyyMMddHHmmss"

    }

}

 

$RegistryPlaceholder = "local-build"

 

$sttmBuilderImage   = "$RegistryPlaceholder/sttm-builder:$ImageTag"

$automapImage       = "$RegistryPlaceholder/sttm-automap-worker:$ImageTag"

$frontendImage      = "$RegistryPlaceholder/frontend:$ImageTag"

$nginxImage         = "$RegistryPlaceholder/nginx:$ImageTag"

 

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

 

Write-Host ""

Write-Host "==> Building images with tag: $ImageTag"

Write-Host "==> Output directory: $OutputDir"

 

# Ensure knowledge directory exists (may be gitignored)

$knowledgeDir = Join-Path $RootDir "services\sttm-builder\knowledge"

if (-not (Test-Path $knowledgeDir)) {

    Write-Host "==> Creating empty knowledge directory (not in repo)"

    New-Item -ItemType Directory -Force -Path $knowledgeDir | Out-Null

}

 

# Build sttm-builder

Write-Host ""

Write-Host "==> Building sttm-builder"

docker build --platform linux/amd64 `

    --build-arg PYTHON_BASE_IMAGE=python:3.11-slim `

    -t $sttmBuilderImage `

    (Join-Path $RootDir "services\sttm-builder")

if ($LASTEXITCODE -ne 0) { throw "sttm-builder build failed" }

 

# Build sttm-automap-worker

Write-Host ""

Write-Host "==> Building sttm-automap-worker"

docker build --platform linux/amd64 `

    --build-arg PYTHON_BASE_IMAGE=python:3.11-slim `

    -t $automapImage `

    (Join-Path $RootDir "services\sttm-builder")

if ($LASTEXITCODE -ne 0) { throw "sttm-automap-worker build failed" }

 

# Build frontend

Write-Host ""

Write-Host "==> Building frontend"

docker build --platform linux/amd64 `

    --build-arg NODE_BASE_IMAGE=node:22-slim `

    -t $frontendImage `

    (Join-Path $RootDir "frontend")

if ($LASTEXITCODE -ne 0) { throw "frontend build failed" }

 

# Build nginx

Write-Host ""

Write-Host "==> Building nginx"

docker build --platform linux/amd64 `

    --build-arg NGINX_BASE_IMAGE=nginx:1.27-alpine `

    -t $nginxImage `

    (Join-Path $RootDir "nginx")

if ($LASTEXITCODE -ne 0) { throw "nginx build failed" }

 

# Save as tar files

Write-Host ""

Write-Host "==> Saving images as tar files to $OutputDir"

 

$images = @{

    "sttm-builder"        = $sttmBuilderImage

    "sttm-automap-worker" = $automapImage

    "frontend"            = $frontendImage

    "nginx"               = $nginxImage

}

 

foreach ($name in $images.Keys) {

    $tarPath = Join-Path $OutputDir "$name-$ImageTag.tar"

    Write-Host "==> Saving $name -> $tarPath"

    docker save $images[$name] -o $tarPath

    if ($LASTEXITCODE -ne 0) { throw "Failed to save $name" }

    Write-Host "    Saved: $tarPath ($([math]::Round((Get-Item $tarPath).Length / 1MB, 1)) MB)"

}

 

# Write a metadata file so the receiver knows the tag

$metaPath = Join-Path $OutputDir "image-tag.txt"

Set-Content -Path $metaPath -Value $ImageTag

 

Write-Host ""

Write-Host "Done! Share the following files from $OutputDir with the person doing the push:"

foreach ($name in $images.Keys) {

    Write-Host "  - $name-$ImageTag.tar"

}

Write-Host "  - image-tag.txt"

Write-Host ""

Write-Host "Image tag: $ImageTag"