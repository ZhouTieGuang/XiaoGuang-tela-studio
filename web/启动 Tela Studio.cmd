@echo off
setlocal
title Tela Studio
cd /d "%~dp0"

set "PY="
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)

if not defined PY (
  echo.
  echo   [ERROR] Python not found.
  echo   Install Python 3.9+ and enable "Add python.exe to PATH",
  echo   then run: python tela-studio.py
  echo.
  pause
  exit /b 1
)

%PY% "%~dp0tela-studio.py" %*
if errorlevel 1 pause
