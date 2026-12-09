@echo off
setlocal
where py >nul 2>&1
if %errorlevel%==0 (
  py -3 "%~dp0win_setup.py" %1
) else (
  python "%~dp0win_setup.py" %1
)
set "bridge_exit=%errorlevel%"
echo.
pause
exit /b %bridge_exit%
