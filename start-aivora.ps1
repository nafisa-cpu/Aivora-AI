<#
.SYNOPSIS
    AIVORA Unified Launcher for Windows 10/11 (Google Gemini Backend + React Frontend).
.DESCRIPTION
    Checks Python .venv, Node.js, backend .env (including GEMINI_API_KEY status),
    avoids duplicate processes on ports 8000 and 5173, and launches both servers.
#>

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$NodeModules = Join-Path $FrontendDir "node_modules"
$EnvFile = Join-Path $BackendDir ".env"
$EnvExample = Join-Path $BackendDir ".env.example"

function Test-LocalPort {
    param([int]$Port)
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $connected = $iar.AsyncWaitHandle.WaitOne(400, $false)
        if ($connected -and $client.Connected) {
            $client.EndConnect($iar)
            $client.Close()
            return $true
        }
        $client.Close()
    } catch {}
    return $false
}

Write-Host "=== AIVORA Unified System Check ===" -ForegroundColor Cyan

if (-not (Test-Path $VenvPython)) {
    Write-Host "[MISSING] Python venv not found at $VenvPython" -ForegroundColor Red
    exit 1
}
Write-Host "[OK] Python virtual environment found." -ForegroundColor Green

if (-not (Get-Command node -ErrorAction SilentlyContinue) -or -not (Test-Path $NodeModules)) {
    Write-Host "[MISSING] Node.js or frontend node_modules missing." -ForegroundColor Red
    exit 1
}
Write-Host "[OK] Frontend dependencies found." -ForegroundColor Green

if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    $secret = & $VenvPython -c "import secrets; print(secrets.token_urlsafe(48))"
    $raw = Get-Content $EnvExample -Raw
    $raw.Replace("replace-with-a-long-random-secret", $secret.Trim()) | Set-Content $EnvFile -Encoding UTF8
    Write-Host "[CREATED] Generated backend\.env (add GEMINI_API_KEY to activate Gemini)." -ForegroundColor Yellow
} else {
    $envTxt = Get-Content $EnvFile -Raw
    if ($envTxt -match "(?m)^GEMINI_API_KEY=\s*(your_key_here)?\s*$") {
        Write-Host "[WARNING] GEMINI_API_KEY in backend\.env is still a placeholder. Set your Google AI Studio key." -ForegroundColor Yellow
    } else {
        Write-Host "[OK] backend\.env present with GEMINI_API_KEY configured." -ForegroundColor Green
    }
}

if (Test-LocalPort -Port 8000) {
    Write-Host "[SKIP] AIVORA backend is already listening on http://127.0.0.1:8000." -ForegroundColor Cyan
} else {
    Write-Host "[START] Launching AIVORA backend on http://127.0.0.1:8000..." -ForegroundColor Green
    Start-Process -FilePath "powershell.exe" -ArgumentList "-NoExit", "-Command", "Set-Location '$BackendDir'; .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
}

if (Test-LocalPort -Port 5173) {
    Write-Host "[SKIP] AIVORA frontend is already listening on http://127.0.0.1:5173." -ForegroundColor Cyan
} else {
    Write-Host "[START] Launching AIVORA frontend on http://127.0.0.1:5173..." -ForegroundColor Green
    Start-Process -FilePath "powershell.exe" -ArgumentList "-NoExit", "-Command", "Set-Location '$FrontendDir'; npm run dev -- --host 127.0.0.1 --port 5173"
}

Write-Host "`nOpen http://127.0.0.1:5173 in your browser." -ForegroundColor Cyan
