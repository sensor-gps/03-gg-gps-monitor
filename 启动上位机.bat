@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
where python >nul 2>&1
if errorlevel 1 (
  echo [??] ??? Python????? Python 3.10+ ??? Add Python to PATH?
  pause
  exit /b 1
)
python "%~dp0app.py"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
  echo.
  echo [??] ????????? %EXIT_CODE%?
  pause
)
exit /b %EXIT_CODE%
