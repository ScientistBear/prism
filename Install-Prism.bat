@echo off
rem Set Prism up on this computer: Python and its packages, shortcuts, and (if you want) Ollama.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\install.ps1" %*
echo.
pause
