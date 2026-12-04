"""Download a chat answer as Word, Excel or printable HTML (see ``app.services.exportar``)."""

from __future__ import annotations

import logging
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth.context import AuthContext
from app.services.exportar import FORMATOS, MAX_CARACTERES, exportar, nombre_archivo
from app.users import require_session_context

logger = logging.getLogger(__name__)

router = APIRouter()


class ExportarRequest(BaseModel):
    markdown: str = Field(min_length=1, max_length=MAX_CARACTERES)
    formato: Literal["docx", "xlsx", "html"]
    titulo: str | None = Field(default=None, max_length=200)


@router.post("/exportar")
async def exportar_respuesta(
    body: ExportarRequest,
    _auth: AuthContext = Depends(require_session_context),
) -> Response:
    try:
        contenido = await run_in_threadpool(exportar, body.markdown, body.formato, body.titulo)
    except Exception as error:
        logger.exception("No se pudo exportar la respuesta a %s", body.formato)
        raise HTTPException(status_code=500, detail="No se pudo crear el archivo") from error

    nombre = nombre_archivo(body.titulo, body.formato)
    return Response(
        content=contenido,
        media_type=FORMATOS[body.formato],
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(nombre)}",
            "Cache-Control": "no-store",
        },
    )
