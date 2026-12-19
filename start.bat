@echo off
rem ============================================================
rem  AIselfagent launcher
rem  NOTE: keep this file pure ASCII. cmd.exe mis-parses
rem  non-ASCII characters in .bat files even under chcp 65001.
rem ============================================================
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul 2>nul
cd /d "%~dp0"

if not exist "logs" mkdir "logs" >nul 2>nul
set "LOG=%~dp0logs\launcher.log"
echo. >>"%LOG%"
echo ==== %date% %time% ==== >>"%LOG%"

set "PY="
set "CAND="

rem ---------- 1. portable python shipped inside the project ----------
call :take "%~dp0runtime\python\python.exe"

rem ---------- 2. the py launcher, resolved to a real exe ----------
for /f "delims=" %%E in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do call :take "%%E"

rem ---------- 3. WorkBuddy's bundled python ----------
for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do call :take "%%~fD\python.exe"

rem ---------- 4. normal per-user / machine installs ----------
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do call :take "%%~fD\python.exe"
for /d %%D in ("%ProgramFiles%\Python3*") do call :take "%%~fD\python.exe"
for /d %%D in ("C:\Python3*") do call :take "%%~fD\python.exe"

rem ---------- 5. anything named python on PATH, minus the Store stub ----------
for /f "delims=" %%P in ('where python 2^>nul') do call :take_path "%%P"
for /f "delims=" %%P in ('where python3 2^>nul') do call :take_path "%%P"

if not defined PY goto :nopython

echo Using Python: %PY%
echo Using Python: %PY% >>"%LOG%"
echo.
"%PY%" run.py
set "RC=%errorlevel%"

if "%RC%"=="0" goto :done
if "%RC%"=="130" goto :done
goto :failed


rem ============================================================
:take
rem accept %1 as the interpreter if it is a real, runnable python
if defined PY goto :eof
set "CAND=%~1"
if not exist "%CAND%" goto :eof
"%CAND%" -c "import sys" >nul 2>nul
if errorlevel 1 goto :eof
set "PY=%CAND%"
goto :eof

:take_path
rem same as :take but skips the Microsoft Store redirector
if defined PY goto :eof
set "CAND=%~1"
if /i not "!CAND:WindowsApps=!"=="!CAND!" goto :eof
call :take "%CAND%"
goto :eof


rem ============================================================
:done
endlocal
exit /b 0

:failed
echo.
echo ============================================================
echo  AIselfagent stopped, exit code %RC%
echo  Log folder: %~dp0logs
echo ============================================================
pause
endlocal
exit /b 1

:nopython
echo.
echo ============================================================
echo  Python 3.10+ was NOT found on this computer.
echo.
echo  Heads up: if "python" does exist on your PATH it is most
echo  likely the Microsoft Store placeholder, which only opens
echo  the Store and quits - it cannot run this app.
echo.
echo  Fix it with any ONE of these:
echo.
echo   1. Install Python 3.12 from https://www.python.org/downloads
echo      and tick "Add python.exe to PATH" during setup.
echo.
echo   2. Or drop a portable Python into this folder as
echo         runtime\python\python.exe
echo      then run this file again.
echo.
echo  A detailed Chinese guide will open in Notepad now.
echo ============================================================
if exist "%~dp0python_missing.txt" start "" notepad "%~dp0python_missing.txt"
pause
endlocal
exit /b 1
