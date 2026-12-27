@echo off
setlocal
if "%~1"=="" title Jinja
set "JINJA_PYTHON=python"
if exist "%~dp0.venv\Scripts\python.exe" set "JINJA_PYTHON=%~dp0.venv\Scripts\python.exe"
"%JINJA_PYTHON%" -B -X utf8 "%~dp0jinja_chat.py" %*
exit /b %errorlevel%
