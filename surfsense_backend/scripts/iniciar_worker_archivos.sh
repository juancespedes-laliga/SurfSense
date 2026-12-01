#!/bin/bash
# Worker que indexa los archivos de la carpeta compartida, varios a la vez.
#
# Cuantos procesos usa se calcula al arrancar:
#   - nucleos usables = nucleos del equipo - NUCLEOS_LIBRES (por defecto 2),
#     asi siempre quedan nucleos libres para el resto del sistema.
#   - cada proceso carga su propia copia de los modelos de Docling (~1.4 GB),
#     asi que tampoco se lanzan mas procesos de los que caben en la RAM.
#   - los nucleos usables se reparten entre los procesos (hilos por proceso),
#     de modo que entre todos nunca usan mas que los nucleos usables.
#
# Variables (opcionales, en docker/.env o en docker-compose.app.yml):
#   NUCLEOS_LIBRES      nucleos que se dejan libres (por defecto 2)
#   ARCHIVOS_PROCESOS   forzar un numero de procesos (igual se respeta el limite de nucleos)
#   MB_POR_PROCESO      RAM estimada por proceso (por defecto 1400)
#   MB_BASE             RAM del proceso principal de Celery (por defecto 1024)
set -e

NUCLEOS=$(nproc)
LIBRES=${NUCLEOS_LIBRES:-2}
MB_POR_PROCESO=${MB_POR_PROCESO:-1400}
MB_BASE=${MB_BASE:-1024}

USABLES=$(( NUCLEOS - LIBRES ))
# Si Docker limita los nucleos del contenedor (cpus: en el compose), no pasarse.
read -r CUOTA PERIODO < /sys/fs/cgroup/cpu.max 2>/dev/null || CUOTA=max
if [ "$CUOTA" != "max" ] && [ -n "$PERIODO" ]; then
    LIMITE_CPU=$(( CUOTA / PERIODO ))
    [ "$LIMITE_CPU" -lt "$USABLES" ] && USABLES=$LIMITE_CPU
fi
[ "$USABLES" -lt 1 ] && USABLES=1

# Limite de RAM del contenedor (mem_limit); si no tiene, la RAM total visible.
LIMITE=$(cat /sys/fs/cgroup/memory.max 2>/dev/null || echo max)
if [ -z "$LIMITE" ] || [ "$LIMITE" = "max" ]; then
    LIMITE_MB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 ))
else
    LIMITE_MB=$(( LIMITE / 1024 / 1024 ))
fi
POR_RAM=$(( (LIMITE_MB - MB_BASE) / MB_POR_PROCESO ))
[ "$POR_RAM" -lt 1 ] && POR_RAM=1

if [ -n "${ARCHIVOS_PROCESOS}" ]; then
    PROCESOS=${ARCHIVOS_PROCESOS}
else
    PROCESOS=$(( USABLES < POR_RAM ? USABLES : POR_RAM ))
fi
[ "$PROCESOS" -gt "$USABLES" ] && PROCESOS=$USABLES
[ "$PROCESOS" -lt 1 ] && PROCESOS=1

HILOS=$(( USABLES / PROCESOS ))
[ "$HILOS" -lt 1 ] && HILOS=1
export OMP_NUM_THREADS=$HILOS MKL_NUM_THREADS=$HILOS OPENBLAS_NUM_THREADS=$HILOS

# Si un proceso pasa de este tamano (fugas de memoria) se reemplaza al terminar su archivo.
MAX_KB=$(( (MB_POR_PROCESO + 1600) * 1024 ))
COLA="${CELERY_TASK_DEFAULT_QUEUE:-surfsense}.archivos"

echo "Worker de archivos: ${NUCLEOS} nucleos (${LIBRES} libres), RAM ${LIMITE_MB} MB"
echo "  -> ${PROCESOS} procesos x ${HILOS} hilos (por RAM caben ${POR_RAM}), cola ${COLA}"

exec celery -A app.celery_app worker \
    --loglevel=info \
    --concurrency="${PROCESOS}" \
    --max-tasks-per-child="${CELERY_MAX_TASKS_PER_CHILD:-50}" \
    --max-memory-per-child="${MAX_KB}" \
    --prefetch-multiplier=1 \
    -Ofair \
    --queues="${COLA}" \
    -n "archivos@%h"
