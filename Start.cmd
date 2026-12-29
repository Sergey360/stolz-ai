@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
call .\stolz.cmd --open-window
set "status=%errorlevel%"
popd
if not "%status%"=="0" pause
exit /b %status%
