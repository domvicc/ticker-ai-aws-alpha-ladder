@echo off
setlocal
set "project_python=%~dp0.venv\Scripts\python.exe"
if not exist "%project_python%" (
    echo Project Python was not found. Create .venv and install the project. See README.md. 1>&2
    exit /b 2
)
cd /d "%~dp0"
"%project_python%" -B -m alpha_ladder %*
exit /b %errorlevel%
