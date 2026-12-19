@echo off
chcp 65001 >nul
title DocTranslateFR - Studio de traduction PDF & Word
cd /d "%~dp0"

echo.
echo  =============================================
echo   DocTranslateFR - Demarrage du serveur local
echo  =============================================
echo.
echo  Interface disponible sur : http://127.0.0.1:8765
echo  (Fermez cette fenetre pour arreter le logiciel)
echo.

start "" cmd /c "timeout /t 2 >nul & start http://127.0.0.1:8765"
".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
