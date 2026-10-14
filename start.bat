@echo off
title Deployment Manager (JAR + BeX5)
echo ===================================
echo   Deployment Manager (JAR + BeX5)
echo   http://localhost:5000
echo   Press Ctrl+C to stop
echo ===================================
echo.
cd /d "%~dp0"
python app.py
pause