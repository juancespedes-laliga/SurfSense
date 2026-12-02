"""Serve figures saved from parsed documents (see ``app.services.figures``).

Chat answers show them with a plain ``<img>``, which cannot send the bearer
token, so this route is open: a figure is reachable only by the SHA-256 of its
own bytes, which appears only in chunks of the workspace that indexed it.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.services.figures import figure_path

router = APIRouter()


@router.get("/figuras/{name}", include_in_schema=False)
async def get_figure(name: str) -> FileResponse:
    path = figure_path(name)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Figure not found")
    return FileResponse(
        path,
        media_type="image/png",
        # Content-addressed: the same name always holds the same bytes.
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )
