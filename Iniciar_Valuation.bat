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

echo Iniciando ValuationIA B3 (Python/FastAPI) na porta %PORT%...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-RestMethod -Uri 'http://localhost:%PORT%/api/health' -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if %errorlevel% neq 0 (
    start "ValuationIA Server" /min "%PY%" "%ROOT%server.py" --port %PORT%
    timeout /t 2 /nobreak >nul
)

start "" "http://localhost:%PORT%/"
endlocal
