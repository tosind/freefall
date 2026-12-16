@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Freefall - West Work
"%~dp0brain\python\python.exe" -I -B -X utf8 -m freefall.windows_preview
if errorlevel 1 (
    echo Freefall could not start. Extract the entire ZIP to a local folder and check the error above.
    pause
    exit /b 1
)
