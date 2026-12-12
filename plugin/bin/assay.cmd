@echo off
rem Run the assay CLI with Assay's venv from PowerShell or cmd on Windows. Claude Code itself (hooks, its Bash
rem tool) uses bin/assay in Git Bash; this is for typing assay commands yourself, e.g. assay secret set.
setlocal
set "PLUGIN_ROOT=%~dp0.."
if defined ASSAY_HOME (set "QA_HOME=%ASSAY_HOME%") else (set "QA_HOME=%USERPROFILE%\.assay")
set "PY=%QA_HOME%\venv\Scripts\python.exe"
if not exist "%PY%" (
  echo {"ok": false, "error": {"code": "unavailable", "message": "Assay is not installed yet: run /assay:setup in Claude Code"}}
  exit /b 1
)
set "PYTHONUTF8=1"
if defined PYTHONPATH (set "PYTHONPATH=%PLUGIN_ROOT%;%PYTHONPATH%") else (set "PYTHONPATH=%PLUGIN_ROOT%")
"%PY%" -m assay %*
exit /b %ERRORLEVEL%
