$ErrorActionPreference = 'Stop'
$researchRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location $researchRoot
try {
    & (Join-Path $researchRoot '.venv\Scripts\python.exe') -m memecoin.operations.telegram_setup setup
} finally {
    Pop-Location
}
