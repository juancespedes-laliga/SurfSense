"""Mantiene sincronizadas con SurfSense las carpetas compartidas de la lista.

La lista se maneja desde la web (Documentos -> "Carpetas compartidas"): ahi se
pone la direccion, por ejemplo \\\\160.1.1.230\\Calidad\\Manuales, y se guarda en
carpetas_red.json (ver app/services/carpetas_red.py). Este script la vuelve a
leer en cada vuelta, asi que una carpeta nueva empieza a sincronizarse sola en
pocos segundos, sin reiniciar nada.

Para cada carpeta: la monta (solo lectura, con la cuenta del dominio de
docker/.env) y compara nombres, fechas y tamanos de los archivos (muy liviano).
Si algo cambio (archivo nuevo, modificado o borrado) le pide al worker que
sincronice esa carpeta: agrega lo nuevo, actualiza lo modificado y elimina lo
que ya no esta. Los archivos que no cambiaron no se vuelven a procesar.

El avance de cada carpeta queda en carpetas_red_estado.json, que la web muestra.

La primera vez, si la lista no existe todavia y SYNC_CARPETA tiene una
direccion de red, esa carpeta se agrega a la lista (la de siempre).

Corre en el contenedor "sincronizador" (docker/docker-compose.app.yml).
"""

import argparse
import asyncio
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import asyncpg
from celery import Celery
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from app.services import carpetas_red  # noqa: E402

EXTENSIONES_POR_DEFECTO = ".pdf,.docx,.xlsx,.pptx"  # formatos que Docling sabe leer
# Mismos excluidos que usa SurfSense para carpetas locales, mas las carpetas de
# la compartida que no se deben indexar. OBSOLETO guarda versiones viejas de los
# documentos: indexarla mezcla normas vencidas en las respuestas del chat.
EXCLUIDOS = [
    ".git",
    "node_modules",
    "__pycache__",
    ".DS_Store",
    ".obsidian",
    ".trash",
    "OBSOLETO",
]
ESPERA_TRAS_ERROR = 300  # segundos antes de reintentar si la sincronizacion fallo


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def es_temporal(nombre: str) -> bool:
    # Word/Excel crean "~$archivo.docx" mientras el documento esta abierto.
    return nombre.startswith("~$") or nombre.startswith(".~lock")


def huella(carpeta: str, extensiones: set[str]) -> frozenset:
    """Lista (ruta relativa, fecha, tamano) de cada archivo: si cambia, algo cambio."""
    raiz = Path(carpeta)
    datos = []
    for dirpath, dirnames, filenames in os.walk(raiz):
        dirnames[:] = [d for d in dirnames if d not in EXCLUIDOS]
        rel_dir = Path(dirpath).relative_to(raiz)
        if any(p in EXCLUIDOS for p in rel_dir.parts):
            continue
        # Las carpetas tambien cuentan: SurfSense replica la estructura.
        datos.append(("dir", str(rel_dir)))
        for nombre in filenames:
            if nombre in EXCLUIDOS or es_temporal(nombre):
                continue
            ruta = Path(dirpath) / nombre
            if ruta.suffix.lower() not in extensiones:
                continue
            try:
                st = ruta.stat()
            except OSError:
                continue
            datos.append((str(ruta.relative_to(raiz)), int(st.st_mtime), st.st_size))
    return frozenset(datos)


def contar_archivos(h: frozenset) -> int:
    return sum(1 for d in h if d[0] != "dir")


def db_dsn() -> str:
    url = os.getenv("DATABASE_URL", "")
    if not url:
        sys.exit("No se encontro DATABASE_URL en surfsense_backend/.env")
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def consultar(sql: str, *args):
    conn = await asyncpg.connect(db_dsn())
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def sembrar_lista() -> None:
    """Primera vez: la carpeta de SYNC_CARPETA entra a la lista (si es de red)."""
    if carpetas_red.existe_lista():
        return
    original = os.getenv("SYNC_CARPETA", "").strip()
    carpetas = []
    if original.startswith("\\\\"):
        filas = asyncio.run(consultar("SELECT id, name, user_id FROM workspaces ORDER BY id"))
        nombre = os.getenv("SYNC_WORKSPACE")
        if nombre:
            filas = [f for f in filas if f["name"].lower() == nombre.lower()]
        if filas:
            carpetas.append(
                {
                    "ruta": carpetas_red.normalizar_ruta(original),
                    "workspace_id": filas[0]["id"],
                    "user_id": str(filas[0]["user_id"]),
                    "agregada": carpetas_red.ahora(),
                }
            )
            log(f"Lista nueva con la carpeta de siempre: {carpetas[0]['ruta']}")
    carpetas_red.guardar_carpetas(carpetas)


def buscar_carpeta_raiz(workspace_id: int, nombre: str) -> int | None:
    """Id de la carpeta de SurfSense que refleja la compartida (si ya existe)."""
    filas = asyncio.run(
        consultar(
            "SELECT id FROM folders WHERE workspace_id = $1 AND parent_id IS NULL "
            "AND name = $2 ORDER BY id LIMIT 1",
            workspace_id,
            nombre,
        )
    )
    return filas[0]["id"] if filas else None


class Seguimiento:
    """Lo que el script recuerda de cada carpeta entre vueltas."""

    def __init__(self) -> None:
        self.sincronizada = None  # huella de la ultima sincronizacion exitosa
        self.anterior = None  # huella de la vuelta anterior (para esperar a que termine de copiarse)
        self.no_reintentar_hasta = 0.0
        self.caida = False


def main() -> None:
    p = argparse.ArgumentParser(description="Sincroniza las carpetas compartidas con SurfSense.")
    p.add_argument("--extensiones", default=os.getenv("SYNC_EXTENSIONES", EXTENSIONES_POR_DEFECTO))
    p.add_argument("--cada", type=int, default=int(os.getenv("SYNC_CADA", "15")), help="Segundos entre revisiones.")
    args = p.parse_args()

    extensiones = {
        e.strip().lower() if e.strip().startswith(".") else "." + e.strip().lower()
        for e in args.extensiones.split(",")
        if e.strip()
    }

    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    celery = Celery(
        broker=os.getenv("CELERY_BROKER_URL", redis_url),
        backend=os.getenv("CELERY_RESULT_BACKEND", redis_url),
    )
    cola = os.getenv("CELERY_TASK_DEFAULT_QUEUE", "surfsense")

    sembrar_lista()
    log(f"Archivos: {', '.join(sorted(extensiones))} | revision cada {args.cada} s")
    log("Vigilando las carpetas compartidas de la lista...")

    seguimiento: dict[str, Seguimiento] = {}
    estado = carpetas_red.leer_estado()

    def anotar(ruta: str, **datos) -> None:
        info = estado.setdefault(ruta, {})
        if all(info.get(k) == v for k, v in datos.items()):
            return  # nada nuevo: no se reescribe el archivo en cada vuelta
        info.update(datos, actualizado=carpetas_red.ahora())
        carpetas_red.guardar_estado(estado)

    while True:
        carpetas = carpetas_red.leer_carpetas()
        rutas = {c["ruta"] for c in carpetas}

        # Carpetas quitadas desde la web: se olvidan (la web ya borro sus documentos).
        for ruta in list(seguimiento):
            if ruta not in rutas:
                log(f"Ya no esta en la lista: {ruta}")
                del seguimiento[ruta]
        if set(estado) - rutas:
            estado = {r: v for r, v in estado.items() if r in rutas}
            carpetas_red.guardar_estado(estado)

        for carpeta in carpetas:
            ruta = carpeta["ruta"]
            s = seguimiento.get(ruta)
            if s is None:
                s = seguimiento[ruta] = Seguimiento()
                log(f"Carpeta en la lista: {ruta}")

            try:
                local = carpetas_red.preparar(ruta)
                actual = huella(local, extensiones)
            except OSError as e:
                # Sin acceso a la red o sin permiso: no se toca nada en SurfSense.
                mensaje = str(e) or "No se puede leer la carpeta."
                if not s.caida:
                    log(f"No se puede leer {ruta} ({mensaje}). Reintentando...")
                    s.caida = True
                anotar(ruta, estado="error", mensaje=mensaje)
                continue
            if s.caida:
                log(f"{ruta} volvio a estar disponible.")
                s.caida = False
                anotar(ruta, estado="al_dia" if actual == s.sincronizada else "pendiente", mensaje=None)

            hay_cambios = actual != s.sincronizada
            estable = actual == s.anterior  # igual que la vuelta anterior: ya termino de copiarse
            s.anterior = actual
            if not (hay_cambios and estable and time.time() >= s.no_reintentar_hasta):
                continue

            # Puede haberla quitado alguien desde la web mientras se revisaban las otras.
            if ruta not in {c["ruta"] for c in carpetas_red.leer_carpetas()}:
                continue

            nombre = carpetas_red.nombre_carpeta(ruta)
            motivo = "sincronizacion inicial" if s.sincronizada is None else "se detectaron cambios"
            log(f"{ruta}: {motivo} ({contar_archivos(actual)} archivos). Sincronizando...")
            anotar(ruta, estado="sincronizando", mensaje=None, archivos=contar_archivos(actual))
            tarea = celery.send_task(
                "index_local_folder",
                kwargs={
                    "workspace_id": carpeta["workspace_id"],
                    "user_id": carpeta["user_id"],
                    "folder_path": local,
                    "folder_name": nombre,
                    "exclude_patterns": EXCLUIDOS,
                    "file_extensions": sorted(extensiones),
                    "root_folder_id": buscar_carpeta_raiz(carpeta["workspace_id"], nombre),
                },
                queue=cola,
            )
            try:
                tarea.get(propagate=True, disable_sync_subtasks=False)
                s.sincronizada = actual
                log(f"{ruta}: sincronizacion terminada.")
                anotar(ruta, estado="al_dia", mensaje=None, ultima_sincronizacion=carpetas_red.ahora())
            except Exception as e:
                log(f"{ruta}: la sincronizacion fallo: {e}. Se reintentara en {ESPERA_TRAS_ERROR // 60} min.")
                s.no_reintentar_hasta = time.time() + ESPERA_TRAS_ERROR
                anotar(
                    ruta,
                    estado="error",
                    mensaje=f"La sincronización falló; se reintentará en {ESPERA_TRAS_ERROR // 60} minutos.",
                )

        time.sleep(args.cada)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Detenido.")
