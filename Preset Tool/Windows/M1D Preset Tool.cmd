@echo off
REM SPDX-License-Identifier: GPL-3.0-only
REM Copyright (C) 2026 Project Howe
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import tkinter; import sys; assert sys.version_info >= (3,10)" >nul 2>nul
  if not errorlevel 1 (
    py -3 "%~dp0preset_tool.py" %*
    if errorlevel 1 pause
    exit /b
  )
)
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import tkinter; import sys; assert sys.version_info >= (3,10)" >nul 2>nul
  if not errorlevel 1 (
    python "%~dp0preset_tool.py" %*
    if errorlevel 1 pause
    exit /b
  )
)
echo Python 3.10 or newer with Tcl/Tk is required.
echo Install Python from https://www.python.org/downloads/windows/ and run this again.
echo No presets have been changed.
pause
exit /b 1
