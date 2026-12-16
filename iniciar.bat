@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (echo Abra primeiro o instalar.bat desta mesma pasta. & pause & exit /b 1)
set CLIPADOR_REINICIO=
:inicio
.venv\Scripts\python clipador.py
if %errorlevel%==42 (set CLIPADOR_REINICIO=1& goto inicio)
pause
