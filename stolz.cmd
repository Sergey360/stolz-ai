@echo off
setlocal DisableDelayedExpansion
set "NoDefaultCurrentDirectoryInExePath=1"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
if defined GIGA_PYTHON goto custom
python -I -B -c "import sys; sys.exit(sys.version_info[:2] not in ((3,12),(3,13)))" >nul 2>nul
if not errorlevel 1 goto found
py -3.13 -I -B -c "import sys" >nul 2>nul
if not errorlevel 1 goto recent
py -3.12 -I -B -c "import sys" >nul 2>nul
if not errorlevel 1 goto older
echo Python 3.12 or 3.13 required. Set GIGA_PYTHON to its absolute path. 1>&2
exit /b 1
:custom
"%GIGA_PYTHON%" -I -B -X utf8 "%~dp0run.py" %*
exit /b %errorlevel%
:found
python -I -B -X utf8 "%~dp0run.py" %*
exit /b %errorlevel%
:recent
py -3.13 -I -B -X utf8 "%~dp0run.py" %*
exit /b %errorlevel%
:older
py -3.12 -I -B -X utf8 "%~dp0run.py" %*
exit /b %errorlevel%
