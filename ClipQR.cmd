@echo off
setlocal
cd /d "%~dp0"
where pythonw >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" pythonw "%~dp0clipqr_gui.pyw"
  exit /b 0
)
where pyw >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" pyw -3 "%~dp0clipqr_gui.pyw"
  exit /b 0
)
echo ClipQR needs Python 3 with Tk. Install it from https://www.python.org/downloads/
echo During setup, enable Add python.exe to PATH and leave Tcl/Tk enabled, then run this file again.
pause
exit /b 1
