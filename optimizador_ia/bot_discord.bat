@echo off
chcp 65001 >nul
title Bot de Discord - optimizador con IA local (Soporte 6)
cd /d "%~dp0"
echo.
echo  Bot de Discord del optimizador con IA local. Espera ordenes:
echo    !optimizar [iteraciones]   !estado   !parar
echo  (cierra esta ventana para apagar el bot)
echo.
if not exist discord_bot.json (
  echo  Falta discord_bot.json: sigue la guia de LEEME.md para crear el bot.
  pause
  exit /b 1
)
:bucle
"..\.venv\Scripts\python.exe" -u bot_discord.py
echo.
echo  El bot se ha detenido (codigo %ERRORLEVEL%). Se reinicia en 60 segundos... (cierra la ventana para no reiniciarlo)
timeout /t 60 /nobreak >nul
goto bucle
