@echo off
setlocal
cd /d "%~dp0"

title FinTrustX Launcher

if exist "%~dp0.venv\Scripts\python.exe" (
    set "PATH=%~dp0.venv\Scripts;%PATH%"
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Python was not found in .venv or system PATH.
        pause
        exit /b 1
    )
)

echo Starting FinTrustX Backend API on http://127.0.0.1:8000 ...
start "FinTrustX Backend API (Port 8000)" cmd /k "python -m uvicorn api.main:app --host 0.0.0.0 --port 8000"

echo Starting FinTrustX Frontend Dashboard on http://127.0.0.1:5500 ...
start "FinTrustX Frontend Dashboard (Port 5500)" cmd /k "python -m http.server 5500 --directory frontend"

echo Waiting for servers to initialize...
timeout /t 3 /nobreak >nul

echo Opening FinTrustX Dashboard in your browser...
start "" "http://127.0.0.1:5500"

endlocal
