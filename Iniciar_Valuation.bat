@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "PORT=8787"

echo Iniciando ValuationIA B3 na porta %PORT%...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-RestMethod -Uri 'http://localhost:%PORT%/api/health' -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if %errorlevel% neq 0 (
    start "ValuationIA Server" /min powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%server.ps1" -Port %PORT%
    timeout /t 2 /nobreak >nul
)

start "" "http://localhost:%PORT%/"
endlocal
