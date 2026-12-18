@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "PORT=8787"

echo Reiniciando ValuationIA B3 na porta %PORT%...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match 'server\.ps1' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 1 /nobreak >nul
start "ValuationIA Server" /min powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%server.ps1" -Port %PORT%
timeout /t 2 /nobreak >nul
start "" "http://localhost:%PORT%/"
endlocal
