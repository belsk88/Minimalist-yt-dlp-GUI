@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo   Gerando Minimalist yt-dlp GUI.exe
echo   Pasta: %cd%
echo ==================================================
echo.

if not exist "icon.ico" (
  echo ERRO: icon.ico nao esta nesta pasta.
  pause
  exit /b 1
)
if not exist "minimalist_ytdlp_gui.py" (
  echo ERRO: minimalist_ytdlp_gui.py nao esta nesta pasta.
  pause
  exit /b 1
)

echo [1/3] Limpando builds antigos (build, dist e .spec)...
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul
del /q *.spec 2>nul

echo [2/3] Instalando/atualizando dependencias...
python -m pip install --upgrade pyinstaller pywebview
if errorlevel 1 (
  echo ERRO ao instalar as dependencias.
  pause
  exit /b 1
)

echo [3/3] Gerando o .exe...
python -m PyInstaller --onefile --noconsole --clean --collect-all webview --icon "%cd%\icon.ico" --add-data "icon.ico;." --name "Minimalist yt-dlp GUI" minimalist_ytdlp_gui.py
if errorlevel 1 (
  echo.
  echo FALHOU. Se o erro for sobre o icone, o icon.ico nao e um .ico valido.
  pause
  exit /b 1
)

echo.
echo Atualizando o cache de icones do Windows...
ie4uinit.exe -show

echo.
echo ==================================================
echo   Pronto!  dist\Minimalist yt-dlp GUI.exe
echo ==================================================
pause
