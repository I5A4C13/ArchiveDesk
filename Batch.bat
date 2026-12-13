@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "venvpy=.venv\Scripts\python.exe"
set "seven=%ProgramFiles%\7-Zip\7z.exe"
if exist "%seven%" goto python
for /f "delims=" %%I in ('where 7z.exe 2^>nul') do set "seven=%%I"
if exist "%seven%" goto python
echo Installing 7-Zip for Windows...
winget install --id 7zip.7zip --exact --source winget
if not exist "%seven%" goto nozip
:python
"%venvpy%" -I -c "import sys, tkinter; assert sys.version_info[:2] == (3, 12)" >nul 2>&1
if not errorlevel 1 goto deps
call :findpython
if defined runtime goto create
echo Installing Python 3.12...
winget install --id Python.Python.3.12 --exact --source winget
call :findpython
if not defined runtime goto nopython
:create
echo Creating the ArchiveDesk Python environment...
"%runtime%" -I -m venv .venv
if errorlevel 1 goto failed
:deps
"%venvpy%" -I -c "import tkinter, pdfminer.high_level; from importlib.metadata import version; assert version('pdfminer.six') == '20251230'" >nul 2>&1
if not errorlevel 1 goto launch
echo Installing PDF support...
"%venvpy%" -I -m pip install -r requirements.txt
if errorlevel 1 goto failed
:launch
set "ARCHIVEDESK_7ZIP=%seven%"
"%venvpy%" batch_gui.py
if errorlevel 1 goto failed
popd
exit /b 0

:findpython
set "runtime="
for /f "delims=" %%I in ('py -3.12 -I -c "import sys; print(sys.executable)" 2^>nul') do set "runtime=%%I"
if defined runtime exit /b
for %%I in ("%LocalAppData%\Programs\Python\Python312\python.exe" "%ProgramFiles%\Python312\python.exe") do if exist "%%~I" set "runtime=%%~I"
exit /b

:nozip
echo Install the full Windows edition of 7-Zip, then reopen Batch.bat.
goto failed
:nopython
echo Install Python 3.12 with Tcl/Tk and the Python launcher, then reopen Batch.bat.
:failed
echo Setup or launch failed. Review the message above and retry.
pause
popd
exit /b 1
