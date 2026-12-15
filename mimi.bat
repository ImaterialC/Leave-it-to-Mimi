@echo off
setlocal
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

if not "%~1"=="" (
    py -3.12 -m mimi %*
    exit /b %ERRORLEVEL%
)

:menu
echo ============================================================
echo   Leave-it-to-Mimi  ^|  PriconneRe-TL Localization Pipeline
echo ============================================================
echo   1. One-Click Autonomous Run (API backend)
echo   2. Prepare Parallel Web AI Workspace (extract + seed + split)
echo   3. Import ^& Validate Web AI Responses
echo   4. Export to PriconneRe-TL (Direct folders + Archive duplicates)
echo   5. Undo Latest Export / Archive Run
echo   6. Audit PriconneRe-TL
echo   7. Status Dashboard
echo   0. Exit
echo ============================================================
set /p choice="Select an option [0-7]: "

if "%choice%"=="1" (
    py -3.12 -m mimi run --backend api --apply
    pause
    goto menu
)
if "%choice%"=="2" (
    py -3.12 -m mimi run --backend prepare
    pause
    goto menu
)
if "%choice%"=="3" (
    py -3.12 -m mimi import --promote-clean
    pause
    goto menu
)
if "%choice%"=="4" (
    py -3.12 -m mimi export --apply
    pause
    goto menu
)
if "%choice%"=="5" (
    py -3.12 -m mimi undo --list
    set /p confirm="Undo latest active run? [y/N]: "
    if /i "%confirm%"=="y" py -3.12 -m mimi undo --latest
    pause
    goto menu
)
if "%choice%"=="6" (
    py -3.12 -m mimi audit --emit-fix-workpacks
    pause
    goto menu
)
if "%choice%"=="7" (
    py -3.12 -m mimi status
    pause
    goto menu
)
if "%choice%"=="0" exit /b 0
goto menu
