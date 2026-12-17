@echo off
chcp 65001 >nul
title Mejor pieza del optimizador en CAD + calculo en Workbench
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
rem Sin argumentos: la mejor pieza de la ultima ejecucion (runs\<fecha>\mejor_receta.json) -> runs\<fecha>\cad_manual\
rem Con argumento: la carpeta de una ejecucion, p. ej. pieza_workbench.bat runs\2026-12-17_0155
rem No lanzar mientras corre el optimizador: Ansys Student solo admite una sesion a la vez (el script espera si esta ocupado).
set RUN=%~1
if "%RUN%"=="" for /f "delims=" %%d in ('dir /b /ad /o-n runs ^| findstr /r "^20[0-9][0-9]-"') do if not defined RUN if exist "runs\%%d\mejor_receta.json" set RUN=runs\%%d
echo Ejecucion: %RUN%
"..\.venv\Scripts\python.exe" -u cad_workbench.py "%RUN%\mejor_receta.json" "%RUN%\cad_manual"
echo.
echo  Terminado. La pieza para Workbench es %RUN%\cad_manual\pieza_workbench.scdocx
echo  Pulsa una tecla para cerrar.
pause >nul
