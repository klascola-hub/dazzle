@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

set "VENV_DAZZLE=.venv\Scripts\dazzle.exe"
set "VENV_PYTHON=.venv\Scripts\python.exe"

if not exist "%VENV_DAZZLE%" (
    echo [Dazzle] First-time setup on Windows...
    where py >nul 2>&1
    if !errorlevel! equ 0 (
        py -3.13 --version >nul 2>&1
        if !errorlevel! equ 0 (
            set "PY_CMD=py -3.13"
        ) else (
            set "PY_CMD=py -3"
        )
    ) else (
        set "PY_CMD=python"
    )

    if not exist "%VENV_PYTHON%" (
        echo [Dazzle] Creating virtual environment using !PY_CMD!...
        !PY_CMD! -m venv .venv
        if !errorlevel! neq 0 (
            echo [Dazzle] Failed to create .venv. Make sure Python 3.11+ is installed.
            pause
            exit /b 1
        )
    )

    echo [Dazzle] Installing Dazzle and dependencies...
    "%VENV_PYTHON%" -m pip install --upgrade pip >nul
    "%VENV_PYTHON%" -m pip install -e .
    if !errorlevel! neq 0 (
        echo [Dazzle] Dependency installation failed.
        pause
        exit /b 1
    )
)

echo [Dazzle] Starting dashboard...
"%VENV_DAZZLE%" --config dashboard.local.yaml --open %*
if %errorlevel% neq 0 (
    echo.
    echo [Dazzle] Exited with code %errorlevel%.
    pause
)
