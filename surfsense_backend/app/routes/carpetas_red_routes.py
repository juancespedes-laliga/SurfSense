"""List, add and remove the shared folders a workspace syncs (see ``app.services.carpetas_red``).

Adding only saves the address: the sync container picks it up within seconds,
mounts it and indexes it, and reports progress in the status file shown here.
Removing also deletes the folder's documents from SurfSense (never the files
on the server).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.context import AuthContext
from app.db import Folder, Permission, get_async_session
from app.services import carpetas_red
from app.users import get_auth_context
from app.utils.rbac import check_permission

logger = logging.getLogger(__name__)

router = APIRouter()


class CarpetaRedRequest(BaseModel):
    ruta: str = Field(min_length=3, max_length=1000)


def _misma(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _dentro(hija: str, padre: str) -> bool:
    return hija.lower().startswith(padre.lower().rstrip("\\") + "\\")


def _vista(carpeta: dict, estado: dict) -> dict:
    info = estado.get(carpeta["ruta"], {})
    return {
        "ruta": carpeta["ruta"],
        "nombre": carpetas_red.nombre_carpeta(carpeta["ruta"]),
        "agregada": carpeta.get("agregada"),
        "estado": info.get("estado", "pendiente"),
        "mensaje": info.get("mensaje"),
        "archivos": info.get("archivos"),
        "ultima_sincronizacion": info.get("ultima_sincronizacion"),
    }


@router.get("/workspaces/{workspace_id}/carpetas-red")
async def listar_carpetas_red(
    workspace_id: int,
    session: AsyncSession = Depends(get_async_session),
    auth: AuthContext = Depends(get_auth_context),
) -> list[dict]:
    await check_permission(
        session,
        auth,
        workspace_id,
        Permission.DOCUMENTS_READ.value,
        "No tienes permiso para ver los documentos de este espacio",
    )
    estado = carpetas_red.leer_estado()
    return [
        _vista(c, estado)
        for c in carpetas_red.leer_carpetas()
        if c.get("workspace_id") == workspace_id
    ]


@router.post("/workspaces/{workspace_id}/carpetas-red")
async def agregar_carpeta_red(
    workspace_id: int,
    body: CarpetaRedRequest,
    session: AsyncSession = Depends(get_async_session),
    auth: AuthContext = Depends(get_auth_context),
) -> dict:
    await check_permission(
        session,
        auth,
        workspace_id,
        Permission.DOCUMENTS_CREATE.value,
        "No tienes permiso para agregar documentos en este espacio",
    )
    try:
        ruta = carpetas_red.normalizar_ruta(body.ruta)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None

    carpetas = carpetas_red.leer_carpetas()
    nombre = carpetas_red.nombre_carpeta(ruta)
    for carpeta in carpetas:
        existente = carpeta["ruta"]
        if _misma(existente, ruta):
            raise HTTPException(status_code=409, detail="Esa carpeta ya está en la lista.")
        if carpeta.get("workspace_id") != workspace_id:
            continue
        if _dentro(ruta, existente):
            raise HTTPException(
                status_code=409,
                detail=f"Esa carpeta ya se sincroniza porque está dentro de {existente}.",
            )
        if _dentro(existente, ruta):
            raise HTTPException(
                status_code=409,
                detail=f"Esa carpeta contiene a {existente}, que ya está en la lista. Quítala primero.",
            )
        if _misma(carpetas_red.nombre_carpeta(existente), nombre):
            raise HTTPException(
                status_code=409,
                detail=f"Ya hay una carpeta llamada «{nombre}» en la lista ({existente}).",
            )

    carpetas.append(
        {
            "ruta": ruta,
            "workspace_id": workspace_id,
            "user_id": str(auth.user.id),
            "agregada": carpetas_red.ahora(),
        }
    )
    carpetas_red.guardar_carpetas(carpetas)
    logger.info("Carpeta compartida agregada: %s (espacio %s)", ruta, workspace_id)
    return _vista(carpetas[-1], carpetas_red.leer_estado())


@router.delete("/workspaces/{workspace_id}/carpetas-red")
async def quitar_carpeta_red(
    workspace_id: int,
    ruta: str = Query(min_length=3, max_length=1000),
    session: AsyncSession = Depends(get_async_session),
    auth: AuthContext = Depends(get_auth_context),
) -> dict:
    await check_permission(
        session,
        auth,
        workspace_id,
        Permission.DOCUMENTS_DELETE.value,
        "No tienes permiso para borrar documentos en este espacio",
    )
    carpetas = carpetas_red.leer_carpetas()
    carpeta = next(
        (
            c
            for c in carpetas
            if _misma(c["ruta"], ruta) and c.get("workspace_id") == workspace_id
        ),
        None,
    )
    if carpeta is None:
        raise HTTPException(status_code=404, detail="Esa carpeta no está en la lista.")
    if carpetas_red.leer_estado().get(carpeta["ruta"], {}).get("estado") == "sincronizando":
        raise HTTPException(
            status_code=409,
            detail="La carpeta se está sincronizando. Espera a que termine e inténtalo de nuevo.",
        )

    carpetas_red.guardar_carpetas([c for c in carpetas if c is not carpeta])

    # Its documents leave SurfSense with it; the files on the server stay.
    raiz_id = await session.scalar(
        select(Folder.id)
        .where(
            Folder.workspace_id == workspace_id,
            Folder.parent_id.is_(None),
            Folder.name == carpetas_red.nombre_carpeta(carpeta["ruta"]),
        )
        .order_by(Folder.id)
        .limit(1)
    )
    documentos = 0
    if raiz_id is not None:
        from app.routes.folders_routes import delete_folder

        resultado = await delete_folder(folder_id=raiz_id, session=session, auth=auth)
        documentos = int(resultado.get("documents_queued_for_deletion", 0))
    logger.info(
        "Carpeta compartida quitada: %s (%s documentos a borrar)", carpeta["ruta"], documentos
    )
    return {"ruta": carpeta["ruta"], "documentos_borrados": documentos}
