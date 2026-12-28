@echo off
title Disattiva PMI Control Platform
del /f /q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\PMI_Control_Platform.lnk" >nul 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*backend.main:app*8890*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo Servizio automatico rimosso e fermato. I tuoi dati locali NON sono stati cancellati.
pause
