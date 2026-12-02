"""Recalcula los pedazos y sus vectores de TODOS los documentos con el modelo actual.

Se usa una vez despues de cambiar EMBEDDING_MODEL: los vectores guardados con
el modelo anterior no se pueden comparar con los del nuevo, asi que cada
documento se vuelve a partir y a convertir desde cero. No vuelve a leer los
archivos (usa el texto ya guardado), asi que no pasa por Docling.

Mientras corre, el chat funciona pero busca peor en los documentos que aun no
se han recalculado. Los que fallan se reintentan hasta 3 veces.

Uso (con SurfSense corriendo en Docker), desde la carpeta del proyecto:
    docker cp surfsense_backend\\scripts\\recalcular_embeddings.py surfsense-deps-backend-1:/tmp/recalcular_embeddings.py
    docker exec surfsense-deps-backend-1 python /tmp/recalcular_embeddings.py

Para hacer solo algunos, pasa una parte del nombre del archivo:
    docker exec surfsense-deps-backend-1 python /tmp/recalcular_embeddings.py "SIGPT39"
"""

import asyncio
import logging
import sys
import time

from sqlalchemy import func, or_, select

from app.config import config
from app.db import Chunk, Document
from app.indexing_pipeline.adapters.file_upload_adapter import UploadDocumentAdapter
from app.knowledge_store.settings import knowledge_store_enabled_for
from app.tasks.celery_tasks import get_celery_session_maker

logging.basicConfig(level=logging.WARNING)

# Desde cero: la reconciliacion reusaria los vectores del modelo anterior para
# los pedazos cuyo texto no cambio. Solo afecta a este proceso.
config.CHUNK_RECONCILE_ENABLED = False

INTENTOS = 3


async def main() -> None:
    print(f"Modelo: {config.EMBEDDING_MODEL}", flush=True)
    maker = get_celery_session_maker()
    nombres = [n for n in sys.argv[1:] if n.strip()]
    consulta = select(Document.id).where(Document.source_markdown.is_not(None))
    if nombres:
        consulta = consulta.where(
            or_(*(Document.title.ilike(f"%{n.strip()}%") for n in nombres))
        )
    async with maker() as session:
        ids = (await session.execute(consulta.order_by(Document.id))).scalars().all()
        sin_texto = (
            await session.execute(
                select(func.count()).select_from(Document).where(
                    Document.source_markdown.is_(None)
                )
            )
        ).scalar_one()
    print(f"Documentos a recalcular: {len(ids)}", flush=True)
    if sin_texto and not nombres:
        print(f"(Sin texto guardado, se omiten: {sin_texto})", flush=True)

    inicio = time.perf_counter()
    ok = 0
    pendientes = list(ids)
    for intento in range(1, INTENTOS + 1):
        if not pendientes:
            break
        if intento > 1:
            print(f"\nReintento {intento} de {INTENTOS} para {len(pendientes)} documento(s)...", flush=True)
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
                    pedazos = (
                        await session.execute(
                            select(func.count()).select_from(Chunk).where(
                                Chunk.document_id == doc_id
                            )
                        )
                    ).scalar_one()
                    ok += 1
                    transcurrido = (time.perf_counter() - inicio) / 60
                    print(
                        f"[{n}/{len(pendientes)}] listo en {time.perf_counter() - t:.0f}s "
                        f"({pedazos} pedazos, {transcurrido:.0f} min en total): {titulo}",
                        flush=True,
                    )
                except Exception as e:  # sigue con los demas
                    fallidos.append(doc_id)
                    print(f"[{n}/{len(pendientes)}] FALLO {titulo}: {e}", flush=True)
        pendientes = fallidos

    print(f"\nTerminado en {(time.perf_counter() - inicio) / 60:.0f} min: {ok} listos, {len(pendientes)} con error.")
    if pendientes:
        async with maker() as session:
            titulos = (
                await session.execute(select(Document.title).where(Document.id.in_(pendientes)))
            ).scalars().all()
        print(f"Siguen fallando despues de {INTENTOS} intentos:")
        for titulo in titulos:
            print(f"  - {titulo}")


asyncio.run(main())
