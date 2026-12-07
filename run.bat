@echo off
rem Starts Isomill and opens the GUI. Close Wegstr first.
rem Uses the project's own Python environment in .venv, creating it on first run.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up the Python environment...
  set "PY=python"
  where py >nul 2>nul && set "PY=py -3"
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
  call %%PY%% -m venv .venv || goto :fail
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto :fail
)
".venv\Scripts\python.exe" -m isomill %*
pause
exit /b

:fail
echo Setting up the Python environment failed; see the messages above.
echo Isomill needs Python 3.11 or newer: https://www.python.org/downloads/
pause
