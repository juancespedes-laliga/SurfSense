@echo off
REM Inicia SurfSense completo dentro de Docker: base de datos, redis, API,
REM worker, beat, web y sincronizador de la carpeta compartida.
REM No abre ventanas: los logs se ven en Docker Desktop (Containers > surfsense-deps)
REM o con:  docker compose -p surfsense-deps logs -f
REM La primera vez tarda bastante (construye las imagenes). Despues es rapido.

cd /d "%~dp0"

set "COMPOSE=docker compose -f docker\docker-compose.deps-only.yml -f docker\docker-compose.app.yml"

echo Iniciando SurfSense en Docker...
%COMPOSE% up -d --build
if errorlevel 1 (
    echo.
    echo Algo fallo. Revisa que Docker Desktop este abierto y lee el mensaje de arriba.
    pause
    exit /b 1
)

echo.
echo Listo. Cuando la web termine de arrancar, abre http://localhost:3000/login
echo Para ver los logs: Docker Desktop ^> Containers ^> surfsense-deps
echo.
%COMPOSE% ps
pause
