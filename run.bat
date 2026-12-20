@echo off
setlocal
cd /d "%~dp0"

set "VENV=%~dp0.venv"
set "PYTHON=%VENV%\Scripts\python.exe"
set "SERVER=%~dp0server.py"

if exist "%PYTHON%" goto run

set "BASE_PY="
where py >nul 2>&1
if not errorlevel 1 set "BASE_PY=py -3"
if not defined BASE_PY (
    where python >nul 2>&1
    if not errorlevel 1 set "BASE_PY=python"
)
if not defined BASE_PY (
    echo agent-board: Python 3.10+ not found on PATH. 1>&2
    exit /b 1
)

echo agent-board: building .venv ... 1>&2
%BASE_PY% -m venv "%VENV%"
if errorlevel 1 (
    echo agent-board: could not create .venv. 1>&2
    exit /b 1
)
"%PYTHON%" -m compileall -q "%~dp0server.py" "%~dp0client"

:run
if "%~1"=="" (
    "%PYTHON%" "%SERVER%" --self-test
    echo.
    echo agent-board MCP server uses stdin/stdout. Start it with: run.bat --serve
    echo Register it: .venv\Scripts\python.exe install.py
    echo CLI:         .venv\Scripts\python.exe client\board.py --help
    pause
    exit /b 0
)
"%PYTHON%" "%SERVER%" %*
exit /b %ERRORLEVEL%
