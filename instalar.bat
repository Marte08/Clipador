@echo off
chcp 65001 >nul
cd /d "%~dp0"
python --version || (echo Instale o Python em python.org e marque "Add python.exe to PATH". & pause & exit /b 1)
python -m venv .venv || (pause & exit /b 1)
.venv\Scripts\python -m pip install -r requirements.txt || (echo A instalacao falhou. & pause & exit /b 1)
echo Instalando o suporte a placa NVIDIA, cerca de 1,3 GB...
.venv\Scripts\python -m pip install -r requirements-nvidia.txt || echo Sem suporte a placa de video: o programa vai usar o processador.
echo Pronto! Agora abra o iniciar.bat
pause
