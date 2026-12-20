@echo off
chcp 65001 >nul
title DocTranslateFR - Compilation .exe Windows (Standalone)
cd /d "%~dp0"

set "NOPAUSE=0"
if /I "%~1"=="/nopause" set "NOPAUSE=1"

echo.
echo  =============================================
echo   DocTranslateFR Desktop - Creation du .exe
echo   (Fenetre standalone native via WebView2)
echo  =============================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creation de l'environnement Python...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERREUR] Impossible de creer le venv Python.
        if "%NOPAUSE%"=="0" pause
        exit /b 1
    )
)

echo [2/3] Installation des dependances (pywebview + PyInstaller)...
".venv\Scripts\python.exe" -m pip install -r requirements-desktop.txt
if errorlevel 1 (
    echo [ERREUR] Installation des dependances echouee.
    if "%NOPAUSE%"=="0" pause
    exit /b 1
)

taskkill /F /IM DocTranslateFR.exe >nul 2>&1

echo [3/3] Compilation de DocTranslateFR.exe (mode standalone sans console)...
".venv\Scripts\pyinstaller.exe" ^
  --noconfirm ^
  --clean ^
  --onedir ^
  --windowed ^
  --name "DocTranslateFR" ^
  --icon "static\logo.ico" ^
  --add-data "static;static" ^
  --collect-all "pymupdf" ^
  --collect-all "ctranslate2" ^
  --collect-all "sentencepiece" ^
  --collect-all "langdetect" ^
  --collect-all "docx" ^
  --collect-all "webview" ^
  --collect-all "pythonnet" ^
  --collect-all "clr_loader" ^
  --exclude-module "tkinter" ^
  --exclude-module "pytest" ^
  --exclude-module "matplotlib" ^
  --hidden-import "uvicorn.logging" ^
  --hidden-import "uvicorn.protocols.http.auto" ^
  --hidden-import "uvicorn.lifespan.on" ^
  desktop_app.py

if errorlevel 1 (
    echo [ERREUR] La compilation PyInstaller a echoue.
    if "%NOPAUSE%"=="0" pause
    exit /b 1
)

echo.
echo  =============================================
echo   TERMINE ! Executable standalone genere dans :
echo   dist\DocTranslateFR\DocTranslateFR.exe
echo  =============================================
echo.
if "%NOPAUSE%"=="0" pause
exit /b 0
