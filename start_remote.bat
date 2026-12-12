@echo off
cd /d "%~dp0"
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%~dp0firetv_remote.py"
) else (
    start "" python "%~dp0firetv_remote.py"
)
