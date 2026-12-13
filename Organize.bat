@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo First run: install Python and the dependency as described in README.md.
  pause
  popd
  exit /b 1
)
".venv\Scripts\python.exe" "organize_records.py" %*
set "result=%errorlevel%"
pause
popd
exit /b %result%
