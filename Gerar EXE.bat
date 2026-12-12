@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Gerando o SABOR Convert.exe ...

py -m pip install --user pywebview pyinstaller imageio-ffmpeg pillow
if not exist icone.ico py make_icon.py

for /f "delims=" %%F in ('py -c "import imageio_ffmpeg as f;print(f.get_ffmpeg_exe())"') do set FFMPEG=%%F
copy /y "%FFMPEG%" ffmpeg.exe >nul

py -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "SABOR Convert" --icon icone.ico ^
  --add-data "ui;ui" --add-data "icone.ico;." --add-binary "ffmpeg.exe;." ^
  --collect-all webview --exclude-module imageio_ffmpeg --exclude-module tkinter ^
  server.py

del ffmpeg.exe
echo.
echo Pronto! O programa esta em: dist\SABOR Convert.exe
pause
