@echo off
cd /d "%~dp0"
if exist "dist\VerilogStudio\VerilogStudio.exe" if exist "dist\VerilogStudio\_internal\" (
    start "" "%~dp0dist\VerilogStudio\VerilogStudio.exe" %*
    exit /b
)
if exist "dist\VerilogStudio.exe" (
    start "" "%~dp0dist\VerilogStudio.exe" %*
) else (
    python run_studio.py %*
)
