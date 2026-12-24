@echo off
setlocal
cd /d "%~dp0"
title Tela Studio setup

set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo.
  echo   [ERROR] Python 3.10+ not found.
  echo   Install Python from https://www.python.org/ and tick "Add python.exe to PATH",
  echo   then run setup.cmd again.
  echo.
  pause
  exit /b 1
)

echo [1/2] Python: %PY%
if not exist ".venv\Scripts\python.exe" (
  echo       Creating virtual environment .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo   [ERROR] Failed to create .venv
    pause
    exit /b 1
  )
) else (
  echo       .venv already exists, reusing it.
)

echo [2/2] Installing dependencies from requirements.txt ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo   [ERROR] pip install failed. Check your network or proxy and run setup.cmd again.
  pause
  exit /b 1
)

echo.
echo   Setup done. Run the launcher in this folder to start Tela Studio.
echo.
pause