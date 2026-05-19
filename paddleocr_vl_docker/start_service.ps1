param(
    [string]$ComposeDir = $PSScriptRoot,
    [switch]$Detached
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker is not available in PATH. Install and start Docker Desktop first."
}

$env:DOCKER_CONFIG = Join-Path $ComposeDir ".docker-config"
New-Item -ItemType Directory -Force -Path $env:DOCKER_CONFIG | Out-Null

Push-Location $ComposeDir
try {
    if ($Detached) {
        docker compose up -d
    } else {
        docker compose up
    }
} finally {
    Pop-Location
}
