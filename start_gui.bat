@echo off
chcp 65001 > nul
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "PY_EXE="
set "PY_ARGS="
if exist "%~dp0python_embed\python.exe" (
    set "PY_EXE=%~dp0python_embed\python.exe"
) else (
    where python > nul 2>&1
    if not errorlevel 1 (
        set "PY_EXE=python"
    ) else (
        where py > nul 2>&1
        if not errorlevel 1 (
            set "PY_EXE=py"
            set "PY_ARGS=-3"
        )
    )
)

if "%PY_EXE%"=="" (
    echo [ERROR] Python 3.10+ not found. Please install Python or bundle python_embed.
    pause
    exit /b 1
)

echo [BatchDrawIO] Starting GUI...
"%PY_EXE%" %PY_ARGS% -m batchdrawio gui %*
if errorlevel 1 (
    echo [ERROR] Failed to start BatchDrawIO GUI.
    pause
    exit /b 1
)
endlocal
