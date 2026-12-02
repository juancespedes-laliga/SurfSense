"""Marca para re-procesar los documentos que tienen figuras (imagenes).

Los archivos indexados antes de guardar figuras solo tienen la marca
"<!-- image -->" en lugar de la imagen, y como no cambiaron, la sincronizacion
no los vuelve a leer. Este script borra la "huella" guardada (fecha y hash del
archivo) de esos documentos; en la siguiente pasada el sincronizador vuelve a
leer cada archivo con Docling, guarda sus figuras y actualiza los pedazos.

No borra documentos ni chats. Re-leer archivos con Docling es lento: un PDF
grande puede tardar varios minutos.

Uso (con SurfSense corriendo en Docker), desde la carpeta surfsense_backend:
    docker cp scripts/reindexar_figuras.py surfsense-deps-backend-1:/tmp/reindexar_figuras.py
    docker exec surfsense-deps-backend-1 python /tmp/reindexar_figuras.py
Despues reinicia el sincronizador para que empiece ya:
    docker restart surfsense-deps-sincronizador-1

Para marcar solo algunos, pasa una parte del nombre del archivo:
    docker exec surfsense-deps-backend-1 python /tmp/reindexar_figuras.py "SIGPT39"
"""

import asyncio
import sys

from sqlalchemy import or_, select

from app.db import Document, DocumentType
from app.tasks.celery_tasks import get_celery_session_maker


async def main() -> None:
    nombres = [n for n in sys.argv[1:] if n.strip()]
    consulta = select(Document).where(
        Document.document_type == DocumentType.LOCAL_FOLDER_FILE,
        Document.content.like("%<!-- image -->%"),
    )
    if nombres:
        consulta = consulta.where(
            or_(*(Document.title.ilike(f"%{n.strip()}%") for n in nombres))
        )
    async with get_celery_session_maker()() as session:
        documentos = (await session.execute(consulta)).scalars().all()
        for documento in documentos:
            meta = dict(documento.document_metadata or {})
            meta.pop("mtime", None)
            meta.pop("raw_file_hash", None)
            documento.document_metadata = meta
            print(f"  - {documento.title}")
        await session.commit()
    print(f"\n{len(documentos)} documento(s) marcados para volver a leer.")
    print("Reinicia el sincronizador: docker restart surfsense-deps-sincronizador-1")


asyncio.run(main())
