@echo off
chcp 65001 >nul
title Telegram Deleter Watch Bot
cd /d "%~dp0"

echo Starting bot...
echo.

py bot.py

echo.
echo Bot stopped (exit code %ERRORLEVEL%).
pause
