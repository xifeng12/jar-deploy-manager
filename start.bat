@echo off
setlocal
title Deployment Manager - WSL
set "BROWSER=--open-browser"
if /I "%~1"=="--no-browser" set "BROWSER=--no-browser"
"%SystemRoot%\System32\wsl.exe" --distribution Ubuntu-24.04 --cd /home/deploy --exec /home/deploy/start.sh %BROWSER%
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
    echo Deployment Manager stopped with exit code %RESULT%.
    if /I not "%~1"=="--no-browser" pause
)
exit /b %RESULT%
