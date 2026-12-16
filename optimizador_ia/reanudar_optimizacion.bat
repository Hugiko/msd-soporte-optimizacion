@echo off
rem Lo lanza Windows al iniciar sesion (tarea "MSD optimizador IA - reanudar", ver instalar_reanudacion.bat).
rem Si una optimizacion quedo a medias por un apagado o reinicio (fichero EN_CURSO), la relanza con los mismos
rem argumentos; si no, no hace nada.
cd /d "%~dp0"
if not exist EN_CURSO exit /b 0
set /p ARGS=<EN_CURSO
title Reanudando la optimizacion del Soporte 6
echo  Una optimizacion quedo a medias (apagado o reinicio del PC).
echo  Se reanuda en 90 s (tiempo para que arranque Ollama). Para no reanudarla, cierra esta ventana.
timeout /t 90 /nobreak >nul
if not exist EN_CURSO exit /b 0
start "Optimizador con IA local (Soporte 6)" "%~dp0optimizar_ia.bat" %ARGS%
