@echo off
rem Start Prism (or open the one that's running). The first time, run Install-Prism.bat.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\start-prism.ps1" %*
