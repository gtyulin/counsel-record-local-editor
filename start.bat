@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem --- Start Ollama if it is not running ---
tasklist /fi "imagename eq ollama.exe" | find /i "ollama.exe" >nul || start "" /min "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve
rem --- Find Python ---
set PY=%LOCALAPPDATA%\Python\bin\python.exe
if not exist "%PY%" set PY=python
rem --- Open the browser after 3 seconds, then run the server in this window ---
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8765/"
"%PY%" server.py %*
pause
