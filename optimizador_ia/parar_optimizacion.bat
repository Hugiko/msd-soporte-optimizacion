@echo off
rem Pide al optimizador que pare al terminar la iteracion en curso (no corta un calculo a medias)
type nul > "%~dp0PARAR"
echo Orden de parar enviada: el optimizador parara al terminar la iteracion en curso.
pause
