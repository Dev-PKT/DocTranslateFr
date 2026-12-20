@echo off
chcp 65001 >nul
title DocTranslateFR - Compilation .exe Windows (Standalone)
cd /d "%~dp0"

echo.
echo  =============================================
echo   DocTranslateFR Desktop - Creation du .exe
echo   (Fenetre standalone native via WebView2)
echo  =============================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creation de l'environnement Python...
    python -m venv .venv
)

echo [2/3] Installation des dependances (pywebview + PyInstaller)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements-desktop.txt

taskkill /F /IM DocTranslateFR.exe >nul 2>&1
echo [3/3] Compilation de DocTranslateFR.exe (mode standalone sans console)...
".venv\Scripts\pyinstaller.exe" ^
  --noconfirm ^
  --clean ^
  --onedir ^
  --windowed ^
  --name "DocTranslateFR" ^
  --add-data "static;static" ^
  --add-data "backend;backend" ^
  --collect-all "pymupdf" ^
  --collect-all "ctranslate2" ^
  --collect-all "sentencepiece" ^
  --collect-all "langdetect" ^
  --collect-all "docx" ^
  --collect-all "webview" ^
  --collect-all "pythonnet" ^
  --collect-all "clr_loader" ^
  --hidden-import "uvicorn.logging" ^
  --hidden-import "uvicorn.protocols.http.auto" ^
  --hidden-import "uvicorn.protocols.websockets.auto" ^
  --hidden-import "uvicorn.lifespan.on" ^
  desktop_app.py

echo.
echo  =============================================
echo   TERMINE ! Executable standalone genere dans :
echo   dist\DocTranslateFR\DocTranslateFR.exe
echo.
echo   Les modeles hors-ligne seront sauvegardes
echo   dans dist\DocTranslateFR\data\models\
echo   (Vous pouvez aussi copier votre dossier data\models\ existant)
echo  =============================================
echo.
pause
