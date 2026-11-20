@echo off
cd /d "%~dp0"
python log_converter.py
if errorlevel 1 pause
