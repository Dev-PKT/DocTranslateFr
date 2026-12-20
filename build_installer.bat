@echo off
chcp 65001 >nul
title DocTranslateFR - Creation de l'installateur Windows
cd /d "%~dp0"

echo.
echo  =============================================
echo   DocTranslateFR - Creation du Setup.exe
echo  =============================================
echo.

set "BUNDLE=0"
if /I "%~1"=="offline" set "BUNDLE=1"

if not exist "dist\DocTranslateFR\DocTranslateFR.exe" (
    echo [INFO] Executable introuvable, lancement de build_exe.bat...
    call build_exe.bat /nopause
    if errorlevel 1 (
        echo [ERREUR] Impossible de compiler DocTranslateFR.exe.
        pause
        exit /b 1
    )
)

if "%BUNDLE%"=="1" (
    if not exist "data\models\en_fr" (
        echo [ERREUR] Mode offline demande mais data\models\en_fr est introuvable.
        pause
        exit /b 1
    )
    if not exist "data\models\opus_big_en_fr" (
        echo [ERREUR] Mode offline demande mais data\models\opus_big_en_fr est introuvable.
        pause
        exit /b 1
    )
)

set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC (
    for /f "delims=" %%i in ('where ISCC.exe 2^>nul') do set "ISCC=%%i"
)

if not defined ISCC (
    echo [ERREUR] Inno Setup 6 est introuvable.
    echo Installez-le avec : winget install JRSoftware.InnoSetup
    pause
    exit /b 1
)

taskkill /F /IM DocTranslateFR.exe >nul 2>&1

if "%BUNDLE%"=="1" (
    echo [BUILD] Creation de l'installateur COMPLET ^(avec modeles EN-FR hors-ligne^)...
    "%ISCC%" /DBundleModels=1 installer.iss
) else (
    echo [BUILD] Creation de l'installateur LEGER ^(modeles telechargeables dans l'app^)...
    "%ISCC%" /DBundleModels=0 installer.iss
)

if errorlevel 1 (
    echo [ERREUR] La compilation de l'installateur a echoue.
    pause
    exit /b 1
)

echo.
echo  =============================================
echo   TERMINE ! Installateur pret dans le dossier :
echo   release\
echo  =============================================
echo.
pause
