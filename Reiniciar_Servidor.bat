@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "PORT=8787"
set "PY=%ROOT%.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [ERRO] Ambiente Python .venv nao encontrado.
    echo Execute: py -3.12 -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

echo Reiniciando ValuationIA B3 (Python/FastAPI) na porta %PORT%...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and ($_.CommandLine -match 'server\.py' -or $_.CommandLine -match 'server\.ps1') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 1 /nobreak >nul
start "ValuationIA Server" /min "%PY%" "%ROOT%server.py" --port %PORT%
timeout /t 2 /nobreak >nul
start "" "http://localhost:%PORT%/"
endlocal
