@echo off
setlocal
cd /d "%~dp0"
title Compilation - Lecteur Olympus RS31H

rem ==========================================================================
rem  Compilation complete : environnement, dependances, modeles, executable,
rem  archive de diffusion.   Resultat : release\OlympusAFPA.zip
rem  Voir PROCEDURE_COMPILATION.md pour le detail de chaque etape.
rem ==========================================================================

set "SCRIPT=olympus_AFPA_player.py"
set "APPNAME=OlympusAFPA"

if not exist "%SCRIPT%" goto no_script
where py >nul 2>&1
if errorlevel 1 goto no_python

echo.
echo [1/6] Environnement virtuel...
if not exist ".venv\Scripts\python.exe" py -m venv .venv
if errorlevel 1 goto fail
set "PY=.venv\Scripts\python.exe"

echo.
echo [2/6] Installation des dependances...
"%PY%" -m pip install --upgrade pip >nul
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 goto fail

echo.
echo [3/6] Modeles de transcription...
if exist "models\small\model.bin" goto models_ok
echo      Modele "small" absent : telechargement, acces internet requis.
"%PY%" telecharger_modeles.py small
if not exist "models\small\model.bin" goto fail
:models_ok
echo      Modeles disponibles dans le dossier "models".

echo.
echo [4/6] Compilation avec PyInstaller, cela peut durer plusieurs minutes...
"%PY%" -m PyInstaller --noconfirm --clean --onedir --noconsole --hidden-import hid --collect-all faster_whisper --collect-all ctranslate2 --collect-all onnxruntime --collect-all av --collect-all tkinterdnd2 --name %APPNAME% %SCRIPT%
if errorlevel 1 goto fail
if not exist "dist\%APPNAME%\%APPNAME%.exe" goto fail

echo.
echo [5/6] Copie des modeles dans le programme...
robocopy "models" "dist\%APPNAME%\models" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto fail

echo.
echo [6/6] Creation de l'archive...
copy /y "Installer_sans_admin.bat" "dist\" >nul
copy /y "Desinstaller_sans_admin.bat" "dist\" >nul
if not exist "release" mkdir "release"
if exist "release\%APPNAME%.zip" del /q "release\%APPNAME%.zip"
tar -a -c -f "release\%APPNAME%.zip" -C dist %APPNAME% Installer_sans_admin.bat Desinstaller_sans_admin.bat
if errorlevel 1 goto fail

echo.
echo  ==================================================
echo   TERMINE : release\%APPNAME%.zip
echo   Pensez a tester le programme avant diffusion
echo   (voir la section "Controles" de la procedure).
echo  ==================================================
echo.
pause
exit /b 0

:no_script
echo.
echo ERREUR : le fichier %SCRIPT% est introuvable dans ce dossier.
pause
exit /b 1

:no_python
echo.
echo ERREUR : Python (lanceur "py") est introuvable. Installez Python 64 bits depuis python.org.
pause
exit /b 1

:fail
echo.
echo ECHEC de la compilation. Lisez les messages ci-dessus.
echo Voir la section "Depannage" de PROCEDURE_COMPILATION.md.
pause
exit /b 1
