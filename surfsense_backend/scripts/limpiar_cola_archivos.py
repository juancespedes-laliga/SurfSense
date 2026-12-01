"""Cancela las sincronizaciones de carpeta en curso y vacia la cola de archivos.

Sirve cuando se encolaron archivos que no se querian indexar (por ejemplo, una
carpeta que despues se excluyo). Los documentos que ya se indexaron no se tocan;
la siguiente sincronizacion borra los que ya no correspondan.

Uso (con SurfSense corriendo en Docker):
    docker exec surfsense-deps-sincronizador-1 python scripts/limpiar_cola_archivos.py
Despues reinicia el sincronizador para que vuelva a sincronizar:
    docker restart surfsense-deps-sincronizador-1
"""

import json
import os

from celery import Celery

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
COLA = f"{os.getenv('CELERY_TASK_DEFAULT_QUEUE', 'surfsense')}.archivos"

app = Celery(
    broker=os.getenv("CELERY_BROKER_URL", REDIS_URL),
    backend=os.getenv("CELERY_RESULT_BACKEND", REDIS_URL),
)

with app.connection_for_write() as conn:
    cliente = conn.default_channel.client
    # Tareas que un worker ya tomo pero no termino (Celery las guarda en "unacked").
    sincronizaciones = []
    for valor in cliente.hvals("unacked"):
        try:
            mensaje = json.loads(valor)[0]
            cabeceras = mensaje.get("headers") or {}
        except (ValueError, IndexError, AttributeError):
            continue
        if cabeceras.get("task") == "index_local_folder":
            sincronizaciones.append(cabeceras.get("id"))

    for tarea in sincronizaciones:
        app.control.revoke(tarea, terminate=True, signal="SIGTERM")
        print(f"Sincronizacion cancelada: {tarea}")
    if not sincronizaciones:
        print("No habia sincronizaciones en curso.")

    quitados = conn.default_channel.queue_purge(COLA)
    print(f"Archivos quitados de la cola {COLA}: {quitados}")
