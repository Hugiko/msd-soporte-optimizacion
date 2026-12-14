@echo off
cd /d "%~dp0"
schtasks /Create /TN "MSD bot optimizador IA" /TR "\"%~dp0bot_discord.bat\"" /SC ONLOGON /RL LIMITED /F
echo.
echo  Listo: el bot de Discord se abrira solo cada vez que inicies sesion en Windows.
echo  (para quitarlo: desinstalar_autoarranque_bot.bat)
pause
