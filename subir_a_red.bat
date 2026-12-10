@echo off
chcp 65001 >nul
setlocal

REM ============================================================
REM  Copia el proyecto SurfSense a la carpeta de red de Juan David
REM  Solo copia archivos nuevos o modificados (no borra nada alla)
REM ============================================================

set "ORIGEN=%~dp0"
set "ORIGEN=%ORIGEN:~0,-1%"
set "DESTINO=\\160.1.1.230\Sistemas\Juan David\APLICACIONES_SERVIDOR_160.2.1.22\SurfSense"

echo.
echo Origen : %ORIGEN%
echo Destino: %DESTINO%
echo.

if not exist "\\160.1.1.230\Sistemas\Juan David\APLICACIONES_SERVIDOR_160.2.1.22" (
    echo [ERROR] No se puede acceder a la carpeta de red.
    echo Revisa que estes conectado a la red de la oficina.
    pause
    exit /b 1
)

robocopy "%ORIGEN%" "%DESTINO%" /E /R:2 /W:2 /MT:8 /NP /NFL /NDL ^
    /XD node_modules .venv venv .next __pycache__ .pytest_cache .ruff_cache .mypy_cache .turbo .git ^
    /XF *.pyc

if %ERRORLEVEL% GEQ 8 (
    echo.
    echo [ERROR] Hubo fallas copiando archivos. Codigo: %ERRORLEVEL%
    pause
    exit /b 1
)

echo.
echo [OK] Archivos subidos a la carpeta de red.
pause
endlocal
