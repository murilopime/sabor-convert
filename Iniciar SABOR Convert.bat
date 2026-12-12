@echo off
chcp 65001 >nul
cd /d "%~dp0"
title SABOR Convert

set PY=
where py >nul 2>nul && set PY=py
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Python nao encontrado. Instale em https://www.python.org/downloads/ e marque "Add to PATH".
  pause
  exit /b 1
)

%PY% -c "import imageio_ffmpeg" 2>nul || (
  echo Instalando o motor de conversao FFmpeg - so na primeira vez...
  %PY% -m pip install --user imageio-ffmpeg
)

where pyw >nul 2>nul && (start "" pyw server.py & exit /b 0)
%PY% server.py
