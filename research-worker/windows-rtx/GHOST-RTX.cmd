@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo Run Install-GHOST-RTX.ps1 first.& pause & exit /b 1)
if not exist config.json (echo Enrollment not complete.& pause & exit /b 1)
:menu
cls
echo ========================================
echo       GHOST EDGE - RTX 3070 WORKER
echo ========================================
set /p current=<mode.txt
echo Current mode: %current%
echo.
echo  1. Pause         0%%
echo  2. Eco          10%%
echo  3. Light        25%%
echo  4. Balanced     50%%
echo  5. High         80%%
echo  6. Maximum     100%%
echo  7. Start worker (minimized)
echo  8. Status / latest receipt
echo  9. CUDA qualification
echo  Q. Close menu (worker keeps running)
echo.
choice /c 123456789Q /n /m "Select: "
if errorlevel 10 exit /b
if errorlevel 9 goto benchmark
if errorlevel 8 goto status
if errorlevel 7 goto startworker
if errorlevel 6 (set "new=maximum"&goto setmode)
if errorlevel 5 (set "new=high"&goto setmode)
if errorlevel 4 (set "new=balanced"&goto setmode)
if errorlevel 3 (set "new=light"&goto setmode)
if errorlevel 2 (set "new=eco"&goto setmode)
set "new=pause"
:setmode
>mode.txt echo %new%
if not "%new%"=="pause" start "GHOST RTX worker - close window to stop" /min "%~dp0.venv\Scripts\python.exe" -u "%~dp0worker.py" run
 timeout /t 1 /nobreak >nul
goto menu
:startworker
start "GHOST RTX worker - close window to stop" /min "%~dp0.venv\Scripts\python.exe" -u "%~dp0worker.py" run
 timeout /t 1 /nobreak >nul
goto menu
:status
if exist status.json (".venv\Scripts\python.exe" -m json.tool status.json) else echo No heartbeat recorded yet.
echo.
if exist receipts.jsonl echo Certified results stored in %~dp0receipts.jsonl
pause
goto menu
:benchmark
".venv\Scripts\python.exe" worker.py benchmark
pause
goto menu
