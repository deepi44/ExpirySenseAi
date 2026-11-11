# start-dev.ps1 — ExpirySense AI local development startup script
# Starts the FastAPI backend and a lightweight frontend server consistently,
# checks port availability, waits for the backend health endpoint, and reports
# any startup failures. Does not touch or reset the existing SQLite database.

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location -LiteralPath $scriptDir

# ---- Configuration ----
$BACKEND_PORT = 8000
$FRONTEND_PORT = 5500
$BACKEND_URL = "http://127.0.0.1:$BACKEND_PORT"
$HEALTH_URL = "$BACKEND_URL/api/health"
$VENV_PY = "$scriptDir\.venv\Scripts\python.exe"
$UVICORN_ARGS = @("-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "$BACKEND_PORT")
$MAX_WAIT_SECONDS = 60

Write-Host "================================================" -ForegroundColor Cyan
Write-Host "  ExpirySense AI — Development Startup" -ForegroundColor Cyan
Write-Host "================================================" -ForegroundColor Cyan

# ---- Prerequisite checks ----
Write-Host "`n[1/6] Checking prerequisites…" -ForegroundColor Yellow

if (-not (Test-Path -LiteralPath $VENV_PY)) {
    Write-Error "Virtual environment Python not found at: $VENV_PY`n  Run: python -m venv .venv && .venv\Scripts\pip install -r requirements.txt"
    exit 1
}
Write-Host "  Python venv: OK ($VENV_PY)" -ForegroundColor Green

# Check that the backend package imports
$importCheck = & $VENV_PY -c "import fastapi, sqlalchemy, apscheduler, easyocr; print('deps ok')" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error "Backend dependencies missing or broken:`n$importCheck`n  Run: .venv\Scripts\pip install -r requirements.txt"
    exit 1
}
Write-Host "  Backend dependencies: OK" -ForegroundColor Green

# ---- Port availability ----
Write-Host "`n[2/6] Checking port $BACKEND_PORT availability…" -ForegroundColor Yellow

$portUsed = (Get-NetTCPConnection -LocalPort $BACKEND_PORT -ErrorAction SilentlyContinue).State -eq 'Listen'
if ($portUsed) {
    Write-Error "Port $BACKEND_PORT is already in use. Stop the existing process and retry, or change BACKEND_PORT."
    exit 1
}
Write-Host "  Port $BACKEND_PORT is available." -ForegroundColor Green

# ---- Start backend ----
Write-Host "`n[3/6] Starting FastAPI backend on $BACKEND_URL…" -ForegroundColor Yellow

$backendOutLog = "$scriptDir\logs\backend-dev-out.log"
$backendErrLog = "$scriptDir\logs\backend-dev-err.log"
$null = New-Item -ItemType Directory -Force -Path "$scriptDir\logs" | Out-Null

$backendProcess = Start-Process -FilePath $VENV_PY -ArgumentList $UVICORN_ARGS -WorkingDirectory $scriptDir -RedirectStandardOutput $backendOutLog -RedirectStandardError $backendErrLog -PassThru

Write-Host "  Backend process started (PID $($backendProcess.Id)). Logging to $backendLog" -ForegroundColor Green

# Cleanup backend on exit
function Cleanup {
    Write-Host "`nShutting down backend (PID $($backendProcess.Id))..." -ForegroundColor Yellow
    if ($backendProcess -and $backendProcess.Handle -and -not $backendProcess.HasExited) {
        Stop-Process -Id $backendProcess.Id -Force -ErrorAction SilentlyContinue
    }
}
trap { Cleanup; exit 1 }
Register-EngineEvent PowerShell.Exiting -Action { Cleanup } | Out-Null

# ---- Wait for backend health ----
Write-Host "`n[4/6] Waiting for backend health endpoint ($HEALTH_URL)… (up to $MAX_WAIT_SECONDS s)" -ForegroundColor Yellow

$startTime = Get-Date
$backendReady = $false
while ((Get-Date) - $startTime -lt (New-TimeSpan -Seconds $MAX_WAIT_SECONDS)) {
    if ($backendProcess.HasExited) {
        $log = Get-Content -LiteralPath $backendErrLog -Tail 20 -ErrorAction SilentlyContinue -OutVariable logLines
        Write-Error "Backend process exited unexpectedly. Last log lines:`n$logLines"
        exit 1
    }

    try {
        $resp = Invoke-RestMethod -Uri $HEALTH_URL -Method Get -TimeoutSec 3 -ErrorAction Stop
        if ($resp.status -eq "ok") {
            $backendReady = $true
            break
        }
    } catch {
        # Backend not ready yet; keep polling
    }
    Start-Sleep -Milliseconds 1000
}

if (-not $backendReady) {
    $log = Get-Content -LiteralPath $backendErrLog -Tail 30 -ErrorAction SilentlyContinue
    Write-Error "Backend did not become healthy within $MAX_WAIT_SECONDS seconds. Last log lines:`n$log"
    exit 1
}
$elapsed = ((Get-Date) - $startTime).TotalSeconds
Write-Host "  Backend healthy in $([math]::Round($elapsed, 1))s." -ForegroundColor Green

# ---- Start frontend ----
Write-Host "`n[5/6] Starting frontend server on http://127.0.0.1:$FRONTEND_PORT…" -ForegroundColor Yellow

$frontendPortUsed = (Get-NetTCPConnection -LocalPort $FRONTEND_PORT -ErrorAction SilentlyContinue).State -eq 'Listen'
if ($frontendPortUsed) {
    Write-Warning "Port $FRONTEND_PORT is already in use; frontend may already be running."
} else {
    $frontendOutLog = "$scriptDir\logs\frontend-dev-out.log"
    $frontendErrLog = "$scriptDir\logs\frontend-dev-err.log"
    $frontendArgs = @("-m", "http.server", "$FRONTEND_PORT", "--directory", "$scriptDir\frontend")
    $frontendProcess = Start-Process -FilePath $VENV_PY -ArgumentList $frontendArgs -WorkingDirectory $scriptDir -RedirectStandardOutput $frontendOutLog -RedirectStandardError $frontendErrLog -PassThru
    Write-Host "  Frontend server started (PID $($frontendProcess.Id)). Logging to $frontendOutLog" -ForegroundColor Green

    function CleanupFrontend {
        if ($frontendProcess -and $frontendProcess.Handle -and -not $frontendProcess.HasExited) {
            Stop-Process -Id $frontendProcess.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Register-EngineEvent PowerShell.Exiting -Action { CleanupFrontend } | Out-Null
}

# ---- Open browser ----
Write-Host "`n[6/6] Opening browser…" -ForegroundColor Yellow
$frontendUrl = "http://127.0.0.1:$FRONTEND_PORT/index.html"
try {
    Start-Process $frontendUrl
    Write-Host "  Opened: $frontendUrl" -ForegroundColor Green
} catch {
    Write-Warning "Could not open browser automatically. Navigate manually to: $frontendUrl"
}

Write-Host "`n================================================" -ForegroundColor Cyan
Write-Host "  ExpirySense AI is running!" -ForegroundColor Green
Write-Host "  Frontend: $frontendUrl" -ForegroundColor Green
Write-Host "  Backend:  $BACKEND_URL (docs at $BACKEND_URL/docs)" -ForegroundColor Green
Write-Host "  Health:   $HEALTH_URL" -ForegroundColor Green
Write-Host "================================================" -ForegroundColor Cyan
Write-Host "Press Ctrl+C to stop both servers." -ForegroundColor Gray

# Keep the script running until the user presses Ctrl+C
while ($true) {
    Start-Sleep -Seconds 5
    if ($backendProcess -and $backendProcess.HasExited) {
        Write-Error "Backend process has exited. Check $backendErrLog for details."
        exit 1
    }
}
