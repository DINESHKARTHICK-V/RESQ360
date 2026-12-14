# Start RESQ360 with Waitress + Cloudflare Quick Tunnel (http2)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    Write-Error "Virtual environment not found at $PythonExe"
    exit 1
}

Write-Host "Starting RESQ360 Waitress server on http://127.0.0.1:5000 (8 threads)..." -ForegroundColor Cyan
$ServerProc = Start-Process -FilePath $PythonExe `
    -ArgumentList "-m", "waitress", "--host=127.0.0.1", "--port=5000", "--threads=8", "--call", "backend.app:create_app" `
    -PassThru -NoNewWindow

try {
    $Ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $Resp = Invoke-WebRequest -Uri "http://127.0.0.1:5000/health" -UseBasicParsing -TimeoutSec 2
            if ($Resp.StatusCode -eq 200) {
                $Ready = $true
                break
            }
        } catch {
            # Still starting
        }
    }
    if (-not $Ready) {
        Write-Error "Server failed to respond on /health within 15 seconds."
        exit 1
    }

    Write-Host "Server is healthy! Starting Cloudflare Quick Tunnel (--protocol http2)..." -ForegroundColor Green
    Write-Host "IMPORTANT: Copy the new https://*.trycloudflare.com link printed below." -ForegroundColor Yellow
    Write-Host "NOTE: Every restart generates a new link; share the new link with users/drivers." -ForegroundColor Yellow

    & cloudflared tunnel --url http://127.0.0.1:5000 --protocol http2
}
finally {
    if ($ServerProc -and -not $ServerProc.HasExited) {
        Write-Host "Stopping Waitress server (PID $($ServerProc.Id))..." -ForegroundColor Cyan
        Stop-Process -Id $ServerProc.Id -Force -ErrorAction SilentlyContinue
    }
}
