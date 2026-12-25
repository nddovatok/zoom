@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem Always use Python 3.12+; do not silently start an older pythonw from PATH.
set "PYTHON_EXE="
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable if sys.version_info >= (3, 12) else '')" 2^>nul') do set "PYTHON_EXE=%%P"
if not defined PYTHON_EXE (
  for /f "delims=" %%P in ('python -c "import sys; print(sys.executable if sys.version_info >= (3, 12) else '')" 2^>nul') do set "PYTHON_EXE=%%P"
)

if not defined PYTHON_EXE (
  echo Python 3.12 or newer was not found.
  echo Install Python from https://www.python.org/downloads/windows/
  start "" "https://www.python.org/downloads/windows/"
  pause
  exit /b 1
)

for %%I in ("%PYTHON_EXE%") do set "PYTHONW_EXE=%%~dpIpythonw.exe"
if not exist "%PYTHONW_EXE%" (
  echo pythonw.exe was not found next to:
  echo %PYTHON_EXE%
  echo Repair or reinstall Python 3.12+ with the standard Windows components.
  pause
  exit /b 1
)

rem Close a previous copy started from this same folder to avoid stale local pages.
set "ZOOM_APP_ROOT=%~dp0"
powershell.exe -NoProfile -Command "$root=[IO.Path]::GetFullPath($env:ZOOM_APP_ROOT).TrimEnd('\'); Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -and $_.CommandLine -match 'desktop_app\.py' -and $_.CommandLine.Contains($root) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

start "" "%PYTHONW_EXE%" "%~dp0desktop_app.py"
if errorlevel 1 (
  echo Could not start Zoom Attendance.
  pause
  exit /b 1
)
endlocal
