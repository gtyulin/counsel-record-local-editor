@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem --- Already running? Just open the browser (avoid port conflict on double click) ---
curl.exe -s -o nul --max-time 2 http://127.0.0.1:8765/api/status && (
  start http://127.0.0.1:8765/
  exit /b 0
)
rem --- Find Ollama: PATH first (IT may install it for all users), then the usual folders ---
set OLLAMA=
for /f "delims=" %%i in ('where ollama 2^>nul') do if not defined OLLAMA set "OLLAMA=%%i"
if not defined OLLAMA if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if not defined OLLAMA if exist "%ProgramFiles%\Ollama\ollama.exe" set "OLLAMA=%ProgramFiles%\Ollama\ollama.exe"
rem --- Start Ollama if it is not running ---
tasklist /fi "imagename eq ollama.exe" | find /i "ollama.exe" >nul || (
  if defined OLLAMA (start "" /min "%OLLAMA%" serve) else (echo [!] Ollama not found. AI features will not work.)
)
rem --- Find Python ---
set PY=%LOCALAPPDATA%\Python\bin\python.exe
if not exist "%PY%" set PY=python
rem --- Open the browser after 3 seconds, then run the server in this window ---
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8765/"
"%PY%" server.py %*
pause
