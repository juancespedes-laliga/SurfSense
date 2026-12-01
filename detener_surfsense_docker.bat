@echo off
REM Detiene todos los contenedores de SurfSense. No borra datos
REM (documentos, usuarios y chats quedan guardados en la base de datos).

cd /d "%~dp0"

docker compose -f docker\docker-compose.deps-only.yml -f docker\docker-compose.app.yml stop
echo.
echo SurfSense detenido. Para volver a iniciarlo: iniciar_surfsense_docker.bat
pause
