@echo off
setlocal
title Jinja
python -X utf8 "%~dp0jinja_chat.py"
exit /b %errorlevel%
