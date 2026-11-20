@echo off
cd /d "%~dp0.."
set "PYTHONPATH=%~dp0..\src;%PYTHONPATH%"
python "%~dp0..\src\log_converter.py"
if errorlevel 1 pause
