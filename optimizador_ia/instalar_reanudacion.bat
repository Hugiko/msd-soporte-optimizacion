@echo off
cd /d "%~dp0"
schtasks /Create /TN "MSD optimizador IA - reanudar" /TR "\"%~dp0reanudar_optimizacion.bat\"" /SC ONLOGON /RL LIMITED /F
echo.
echo  Listo: si una optimizacion queda a medias por un apagado o reinicio, se reanuda sola al iniciar sesion.
echo  (para quitarlo: desinstalar_reanudacion.bat)
pause
