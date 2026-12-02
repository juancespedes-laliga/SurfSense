"""Vuelve a partir en pedazos (chunks) los documentos que tienen tablas.

Sirve despues de cambiar como se parten las tablas: los archivos que no
cambiaron no se vuelven a indexar solos, asi que sus citas seguirian mostrando
los pedazos viejos (filas cortadas, sin encabezado). No vuelve a leer los
archivos: usa el texto ya guardado y solo recalcula los pedazos que cambiaron.

Uso (con SurfSense corriendo en Docker), desde la carpeta surfsense_backend:
    docker cp scripts/reindexar_tablas.py surfsense-deps-backend-1:/tmp/reindexar_tablas.py
    docker exec surfsense-deps-backend-1 python /tmp/reindexar_tablas.py

Los que fallan se reintentan solos hasta 3 veces en total.

Para repetir solo algunos (por ejemplo los que fallaron), pasa una parte del
nombre del archivo, entre comillas; se aceptan varios:
    docker exec surfsense-deps-backend-1 python /tmp/reindexar_tablas.py "SIGRG158"
"""

import asyncio
import logging
import sys
import time

from sqlalchemy import or_, select

from app.db import Document
from app.indexing_pipeline.adapters.file_upload_adapter import UploadDocumentAdapter
from app.knowledge_store.settings import knowledge_store_enabled_for
from app.tasks.celery_tasks import get_celery_session_maker

logging.basicConfig(level=logging.WARNING)

# Vueltas en total: los que fallan se reintentan al final de cada vuelta.
INTENTOS = 3


async def main() -> None:
    maker = get_celery_session_maker()
    nombres = [n for n in sys.argv[1:] if n.strip()]
    consulta = select(Document.id).where(Document.source_markdown.like("%|%|%"))
    if nombres:
        consulta = consulta.where(
            or_(*(Document.title.ilike(f"%{n.strip()}%") for n in nombres))
        )
    async with maker() as session:
        ids = (await session.execute(consulta.order_by(Document.id))).scalars().all()
    print(f"Documentos con tablas: {len(ids)}", flush=True)

    ok = 0
    pendientes = list(ids)
    for intento in range(1, INTENTOS + 1):
        if not pendientes:
            break
        if intento > 1:
            print(
                f"\nReintento {intento} de {INTENTOS} para {len(pendientes)} "
                f"documento(s) que fallaron...",
                flush=True,
            )
            await asyncio.sleep(10)
        fallidos: list[int] = []
        for n, doc_id in enumerate(pendientes, 1):
            async with maker() as session:
                document = await session.get(Document, doc_id)
                if document is None:
                    continue
                titulo = document.title
                if await knowledge_store_enabled_for(document.workspace_id):
                    print(f"[{n}/{len(pendientes)}] saltado (knowledge store): {titulo}")
                    continue
                t = time.perf_counter()
                try:
                    await UploadDocumentAdapter(session).reindex(document=document)
                    ok += 1
                    print(
                        f"[{n}/{len(pendientes)}] listo en "
                        f"{time.perf_counter() - t:.0f}s: {titulo}",
                        flush=True,
                    )
                except Exception as e:  # sigue con los demas
                    fallidos.append(doc_id)
                    print(f"[{n}/{len(pendientes)}] FALLO {titulo}: {e}", flush=True)
        pendientes = fallidos

    print(f"\nTerminado: {ok} listos, {len(pendientes)} con error.")
    if pendientes:
        async with maker() as session:
            titulos = (
                await session.execute(
                    select(Document.title).where(Document.id.in_(pendientes))
                )
            ).scalars().all()
        print(f"Siguen fallando despues de {INTENTOS} intentos:")
        for titulo in titulos:
            print(f"  - {titulo}")


asyncio.run(main())
