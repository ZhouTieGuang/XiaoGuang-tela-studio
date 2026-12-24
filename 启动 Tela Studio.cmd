@echo off
setlocal
title Tela Studio
cd /d "%~dp0"

set "PYEXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYEXE%" (
  echo.
  echo   [ERROR] Virtual environment not found: .venv\Scripts\python.exe
  echo   Please run setup.cmd once first, then start again.
  echo.
  pause
  exit /b 1
)

"%PYEXE%" -m studio %*
if errorlevel 1 pause