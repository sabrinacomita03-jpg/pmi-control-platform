@echo off
title Installazione PMI Control Platform (Sempre Attiva)
cd /d "%~dp0"
set "APP_DIR=%~dp0"
set "APP_DIR_NO_SLASH=%APP_DIR:~0,-1%"
set "PORT=8890"

where python >nul 2>nul
if errorlevel 1 (
    echo ERRORE: Python non trovato. Installa Python 3 da https://www.python.org/downloads/ (spuntando "Add Python to PATH").
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo 1/4 Creazione ambiente Python isolato...
    python -m venv .venv
)

echo 2/4 Installazione dipendenze open-source...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt

echo 3/4 Configurazione avvio automatico silenzioso in background...
> "run_background.vbs" echo Set WshShell = CreateObject("WScript.Shell")
>> "run_background.vbs" echo WshShell.CurrentDirectory = "%APP_DIR_NO_SLASH%"
>> "run_background.vbs" echo WshShell.Run """%APP_DIR_NO_SLASH%\.venv\Scripts\pythonw.exe"" -m uvicorn backend.main:app --host 127.0.0.1 --port %PORT%", 0, False

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $sc = $ws.CreateShortcut('%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\PMI_Control_Platform.lnk'); $sc.TargetPath = 'wscript.exe'; $sc.Arguments = '\"%APP_DIR_NO_SLASH%\run_background.vbs\"'; $sc.WorkingDirectory = '%APP_DIR_NO_SLASH%'; $sc.Save()"

> "%USERPROFILE%\Desktop\PMI Control Platform.url" echo [InternetShortcut]
>> "%USERPROFILE%\Desktop\PMI Control Platform.url" echo URL=http://127.0.0.1:%PORT%/

echo 4/4 Avvio immediato in background...
wscript.exe "%APP_DIR_NO_SLASH%\run_background.vbs"
timeout /t 4 /nobreak >nul
start "" "http://127.0.0.1:%PORT%/"
echo.
echo PRONTO! PMI Control Platform resta attiva in background e si avvia ad ogni accensione di Windows.
echo Collegamento creato sul Desktop: PMI Control Platform.url
pause
