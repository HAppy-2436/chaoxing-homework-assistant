@echo off
setlocal
cd /d "%~dp0"

rem ---- Batch files MUST stay pure ASCII: cmd parses them in the
rem ---- console codepage (GBK on zh-CN Windows) and non-ASCII bytes
rem ---- corrupt quoting/parens. All Chinese messages live in bootstrap.py.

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
  echo         Please install Python from https://www.python.org/downloads/
  echo         then double-click the dependency-installer bat and retry.
  pause
  exit /b 1
)

%PY% bootstrap.py start
if errorlevel 1 pause
exit /b 0
