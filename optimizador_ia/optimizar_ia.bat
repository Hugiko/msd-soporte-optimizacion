@echo off
chcp 65001 >nul
title Optimizador con IA local (Soporte 6)
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set ARGS=%*
if "%ARGS%"=="" set ARGS=--iteraciones 10
rem "optimizar_ia.bat 5" equivale a "--iteraciones 5"
echo %~1| findstr /r "^[0-9][0-9]*$" >nul && set ARGS=--iteraciones %*
"..\.venv\Scripts\python.exe" -u optimizador.py %ARGS%
echo.
echo  Terminado. Pulsa una tecla para cerrar.
pause >nul
