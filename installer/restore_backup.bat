@echo off
setlocal enabledelayedexpansion
set "DATA_DIR=%LOCALAPPDATA%\StabiliserLab\data"
set "BACKUP_DIR=%LOCALAPPDATA%\StabiliserLab\backups"
set "DB_FILE=%DATA_DIR%\recipes.db"

echo ============================================
echo   StabiliserLab - Restore Database Backup
echo ============================================
echo.

if not exist "%BACKUP_DIR%\recipes_*.db" (
  echo No backups found in "%BACKUP_DIR%".
  pause
  exit /b 1
)

echo Available backups ^(newest first^):
set COUNT=0
for /f "delims=" %%F in ('dir /b /o-d "%BACKUP_DIR%\recipes_*.db"') do (
  set /a COUNT+=1
  set "FILE_!COUNT!=%%F"
  echo   !COUNT!. %%F
)
echo.
set /p CHOICE="Enter backup number to restore (or press Enter to cancel): "
if "%CHOICE%"=="" exit /b 0

call set "SELECTED=%%FILE_%CHOICE%%%"
if "%SELECTED%"=="" (
  echo Invalid selection.
  pause
  exit /b 1
)

echo.
echo IMPORTANT: Close StabiliserLab before restoring!
pause
if not exist "%DATA_DIR%" mkdir "%DATA_DIR%"
copy /y "%BACKUP_DIR%\%SELECTED%" "%DB_FILE%" >nul
if errorlevel 1 (
  echo Restore failed. Make sure StabiliserLab is closed.
  pause
  exit /b 1
)
echo.
echo Restored "%SELECTED%" to "%DB_FILE%".
pause
