@echo off
cd /d "%~dp0"

netstat -ano | findstr ":8000 " | findstr "LISTENING" >nul
if errorlevel 1 (
  start "Haru Server" /min cmd /c ".venv\Scripts\python.exe -m uvicorn backend.main:app --host 0.0.0.0 --port 8000"
  timeout /t 2 /nobreak >nul
)

if exist "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" (
  start "" "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --app=http://127.0.0.1:8000 --window-size=900,920
) else if exist "C:\Program Files\Google\Chrome\Application\chrome.exe" (
  start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" --app=http://127.0.0.1:8000 --window-size=900,920
) else (
  start "" http://127.0.0.1:8000
)
