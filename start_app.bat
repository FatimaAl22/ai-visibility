@echo off
rem Stops anything still listening on port 5000 (the old copy of the app),
rem then starts the app from this folder. Output also goes to app.log.
cd /d "%~dp0"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:"127.0.0.1:5000 .*LISTENING"') do (
  echo Stopping old app process %%p
  taskkill /PID %%p /F >nul 2>&1
)
timeout /t 1 /nobreak >nul
if not exist "venv\Scripts\python.exe" (
  echo Could not find venv\Scripts\python.exe in %cd%
  pause
  exit /b 1
)
echo Starting the app. Leave this window open; close it to stop the app.
start "" /min cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:5000"
"venv\Scripts\python.exe" -u app.py > app.log 2>&1
echo.
echo The app stopped. Last lines of app.log:
powershell -NoProfile -Command "Get-Content -Tail 30 app.log"
pause
