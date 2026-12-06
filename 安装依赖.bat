@echo off
setlocal
cd /d "%~dp0"

rem ---- Pure ASCII only (see the comment inside the other bat) ----

set "PY="
where py >nul 2>&1
if not errorlevel 1 (
  py -3.10 -c "import sys" >nul 2>&1
  if not errorlevel 1 set "PY=py -3.10"
)
if not defined PY (
  python --version >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo [ERROR] Python 3.10+ not found.
  echo         Please install Python from https://www.python.org/downloads/ first.
  pause
  exit /b 1
)

%PY% bootstrap.py install
if errorlevel 1 pause
exit /b 0
