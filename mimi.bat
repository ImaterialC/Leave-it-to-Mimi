@echo off
setlocal
chcp 65001 >nul 2>&1
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

if not "%~1"=="" (
    py -3.12 -P -m mimi %*
    exit /b %ERRORLEVEL%
)

py -3.12 -P -m mimi launcher
set "MIMI_EXIT_CODE=%ERRORLEVEL%"
if errorlevel 1 pause
exit /b %MIMI_EXIT_CODE%
