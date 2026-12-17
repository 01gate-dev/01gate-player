@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
title 01GATE Player Setup

cd /d "%~dp0"

if not exist "01gate_player.py" (
    echo [01GATE Player] File 01gate_player.py was not found next to 01GATE_Player_Setup.bat.
    echo Please extract all files from the archive into one folder and run 01GATE_Player_Setup.bat again.
    pause
    exit /b 1
)

set "PY_CMD="
python -c "import sys; assert sys.version_info.major == 3" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if "%PY_CMD%"=="" (
    py -3 -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
)

if "%PY_CMD%"=="" (
    echo [01GATE Player] Python 3 was not found on this computer.
    echo.
    echo Download Python 3 from: https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation.
    echo.
    pause
    exit /b 1
)

%PY_CMD% -c "import PyQt6.QtWidgets, PyQt6.QtMultimedia, PyQt6.QtMultimediaWidgets, PyQt6.QtNetwork" >nul 2>&1
if errorlevel 1 (
    echo [01GATE Player] First-time setup: installing PyQt6, please wait...
    echo.
    %PY_CMD% -m pip install PyQt6
    if errorlevel 1 (
        echo.
        echo [01GATE Player] Failed to install PyQt6. Check your internet connection and try again.
        pause
        exit /b 1
    )
)

set "PYW_EXE="
for /f "usebackq delims=" %%I in (`%PY_CMD% -c "import os, sys; p = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'); print(p if os.path.exists(p) else sys.executable)"`) do set "PYW_EXE=%%I"

if "%PYW_EXE%"=="" (
    start "" %PY_CMD% "%~dp001gate_player.py" --setup
) else (
    start "" "%PYW_EXE%" "%~dp001gate_player.py" --setup
)
exit /b 0
