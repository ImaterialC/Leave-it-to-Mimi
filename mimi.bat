@echo off
setlocal
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

if not "%~1"=="" goto run_cli
goto menu

:run_cli
py -3.12 -m mimi %*
exit /b %ERRORLEVEL%

:menu
echo ============================================================
echo   Leave-it-to-Mimi  ^|  $0 PriconneRe-TL Localization Pipeline
echo ============================================================
echo   1. Prepare Parallel Web AI Workspace (extract + seed + split)
echo   2. Run Local Agent CLI Backend (agent-cli)
echo   3. Finish Web AI Session (import + validate + stage/export)
echo   4. Export Full Text/0_MasterDB/ to PriconneRe-TL (--apply)
echo   5. Sync Manual Edits from Text/0_MasterDB/ (7-Gate)
echo   6. Preview Effective XUAT Map Diff (effective-map --staged)
echo   7. Undo Latest Export / Retirement Run
echo   8. Audit PriconneRe-TL
echo   9. Status Dashboard
echo   D. Dispatch translation work
echo   P. Worker progress
echo   C. Collect completed worker responses
echo   0. Exit
echo ============================================================
set /p choice="Select an option [0-9/D/P/C]: "

if "%choice%"=="1" (
    py -3.12 -m mimi run --backend prepare
    pause
    goto menu
)
if "%choice%"=="2" (
    py -3.12 -m mimi run --backend agent-cli
    pause
    goto menu
)
if "%choice%"=="3" (
    py -3.12 -m mimi finish
    pause
    goto menu
)
if "%choice%"=="4" (
    py -3.12 -m mimi export --apply
    pause
    goto menu
)
if "%choice%"=="5" (
    py -3.12 -m mimi sync-edits
    pause
    goto menu
)
if "%choice%"=="6" (
    py -3.12 -m mimi effective-map --staged
    pause
    goto menu
)
if "%choice%"=="7" (
    py -3.12 -m mimi undo --list
    set /p confirm="Undo latest active run? [y/N]: "
    if /i "%confirm%"=="y" py -3.12 -m mimi undo --latest
    pause
    goto menu
)
if "%choice%"=="8" (
    py -3.12 -m mimi audit --emit-fix-workpacks
    pause
    goto menu
)
if "%choice%"=="9" (
    py -3.12 -m mimi status
    pause
    goto menu
)
if /i "%choice%"=="D" (
    py -3.12 -m mimi dispatch --interactive
    pause
    goto menu
)
if /i "%choice%"=="P" (
    py -3.12 -m mimi dispatch --status --open
    pause
    goto menu
)
if /i "%choice%"=="C" (
    py -3.12 -m mimi collect
    pause
    goto menu
)
if "%choice%"=="0" exit /b 0
goto menu
