@echo off
setlocal
title HMS Unified Studio Suite v2.0.0 (Source Mode)

:: Resolve repo root (supports running from repo OR copied to Desktop/Start Menu)
set "REPO_DIR=%~dp0"
if not exist "%REPO_DIR%hms_web_daw_launcher.py" set "REPO_DIR=C:\github\projects\hms-stem-cleaner\"
if not exist "%REPO_DIR%hms_web_daw_launcher.py" (
    echo [ERROR] Could not locate hms_web_daw_launcher.py in "%REPO_DIR%".
    pause
    exit /b 1
)

cd /d "%REPO_DIR%"

:: Ensure UTF-8 console output and writable WebView2 cache (prevents GPU dark-lock)
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"
set "WV2_CACHE=%LOCALAPPDATA%\HMS Studio Suite\WebView2Cache"
if not exist "%WV2_CACHE%" mkdir "%WV2_CACHE%"
set "WEBVIEW2_USER_DATA_FOLDER=%WV2_CACHE%"
set "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--disable-gpu-compositing"

:: Resolve Python interpreter (local .venv -> Python 3.14 -> PATH -> py launcher)
set "PY_EXE="
set "PY_EXTRA="
if exist "%REPO_DIR%.venv\Scripts\python.exe" (
    set "PY_EXE=%REPO_DIR%.venv\Scripts\python.exe"
    goto :py_ready
)
if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    goto :py_ready
)
where python.exe >nul 2>&1
if not errorlevel 1 (
    set "PY_EXE=python.exe"
    goto :py_ready
)
where py.exe >nul 2>&1
if not errorlevel 1 (
    set "PY_EXE=py.exe"
    set "PY_EXTRA=-3"
    goto :py_ready
)

echo [ERROR] Python 3.11+ was not found. Install Python or activate a local .venv.
pause
exit /b 1

:py_ready
echo [SOURCE] Repo   : %REPO_DIR%
echo [SOURCE] Python : %PY_EXE% %PY_EXTRA%

:: Optional Chrome source mode: Launch_HMS_Source.bat --chrome
if /i "%~1"=="--chrome" goto :launch_chrome

echo [LAUNCH] Starting HMS Unified Studio Suite v2.0.0 (Desktop Source Mode)...
"%PY_EXE%" %PY_EXTRA% -u "%REPO_DIR%hms_web_daw_launcher.py" %*
goto :check_err

:launch_chrome
echo [LAUNCH] Starting HMS Unified Studio Suite v2.0.0 (Chrome Web-DAW :8765)...
"%PY_EXE%" %PY_EXTRA% -u "%REPO_DIR%launch_chrome_web_daw.py" %2 %3 %4 %5 %6 %7 %8 %9

:check_err
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] HMS Studio Suite exited with code %EXIT_CODE%. Review the log above.
    pause
)
exit /b %EXIT_CODE%
