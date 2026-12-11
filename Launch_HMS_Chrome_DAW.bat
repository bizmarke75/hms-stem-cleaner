@echo off
title 337 West Productions - HMS Canonical Browser Web-DAW Server (:8765)
cd /d "%~dp0"

set "SCRIPT=%~dp0launch_chrome_web_daw.py"
set "PY314=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"

echo [RUN] Launching HMS Canonical Browser Web-DAW (:8765)...

if exist "%PY314%" (
    "%PY314%" -u "%SCRIPT%"
    goto :check_err
)

where python.exe >nul 2>&1
if errorlevel 1 (
    py -3 -u "%SCRIPT%"
) else (
    python.exe -u "%SCRIPT%"
)

:check_err
if errorlevel 1 (
    echo.
    echo [ERROR] Browser DAW launcher exited with code %errorlevel%. Review the traceback above.
    pause
)
