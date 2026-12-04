"""Shared (SMB) folders the user adds by address, e.g. ``\\\\160.1.1.230\\Calidad\\Manuales``.

The list lives in ``carpetas_red.json`` next to the uploaded files (the API,
the workers and the sync container all mount that folder); the sync container
writes each folder's progress to ``carpetas_red_estado.json``.

Containers reach a share by mounting it on demand under
``/mnt/red/<server>/<share>`` (read-only, with the domain account from
``COMPARTIDA_USUARIO`` / ``COMPARTIDA_CLAVE`` / ``COMPARTIDA_DOMINIO``). Every
container that reads the files (sync and both workers) calls
``asegurar_montaje`` first, so no Docker change is needed to add a folder.

Standard library only: the sync script imports this without the app stack.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

RAIZ_MONTAJES = PurePosixPath(os.getenv("CARPETAS_RED_MONTAJE", "/mnt/red"))

_SERVIDOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_]*$")
_PARTE_INVALIDA_RE = re.compile(r'[\x00-\x1f<>:"|?*]')


def _carpeta_datos() -> Path:
    raiz = os.getenv("FILE_STORAGE_LOCAL_PATH") or ".local_object_store"
    return Path(raiz)


def _archivo_lista() -> Path:
    return _carpeta_datos() / "carpetas_red.json"


def _archivo_estado() -> Path:
    return _carpeta_datos() / "carpetas_red_estado.json"


def ahora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------


def normalizar_ruta(texto: str) -> str:
    """``\\\\server\\share\\sub`` from what the user typed (``//`` and ``smb://`` too).

    Raises ``ValueError`` with a message for the user when it is not an address.
    """
    ruta = (texto or "").strip().strip('"').strip()
    if ruta.lower().startswith("smb://"):
        ruta = "//" + ruta[6:]
    ruta = ruta.replace("/", "\\")
    if not ruta.startswith("\\\\"):
        raise ValueError(
            "La dirección debe empezar con \\\\ , por ejemplo \\\\160.1.1.230\\Calidad\\Manuales"
        )
    partes = [p.strip() for p in ruta[2:].split("\\") if p.strip()]
    if len(partes) < 2:
        raise ValueError(
            "Falta la carpeta compartida después del servidor, por ejemplo \\\\160.1.1.230\\Calidad"
        )
    if not _SERVIDOR_RE.match(partes[0]):
        raise ValueError(f"El nombre del servidor no es válido: {partes[0]}")
    for parte in partes[1:]:
        if parte in {".", ".."} or _PARTE_INVALIDA_RE.search(parte):
            raise ValueError(f"La dirección tiene un nombre de carpeta no válido: {parte}")
    return "\\\\" + "\\".join(partes)


def partes_ruta(unc: str) -> tuple[str, str, list[str]]:
    """(server, share, sub-folders) of a normalized address."""
    partes = unc[2:].split("\\")
    return partes[0], partes[1], partes[2:]


def nombre_carpeta(unc: str) -> str:
    """Name SurfSense gives the synced folder: the last part of the address."""
    return unc.rstrip("\\").split("\\")[-1]


def punto_montaje(servidor: str, recurso: str) -> PurePosixPath:
    return RAIZ_MONTAJES / servidor.lower() / recurso


def ruta_local(unc: str) -> str:
    """Where the address is seen inside the containers (after mounting)."""
    servidor, recurso, sub = partes_ruta(unc)
    return str(punto_montaje(servidor, recurso).joinpath(*sub))


# ---------------------------------------------------------------------------
# Mounting
# ---------------------------------------------------------------------------


class ErrorMontaje(OSError):
    """The share could not be mounted; the message is meant for the user."""


def _escapar(valor: str) -> str:
    # In mount options a comma separates options; the kernel reads ",," as ",".
    return valor.replace(",", ",,")


def _opciones(ip: str) -> str:
    usuario = os.getenv("COMPARTIDA_USUARIO", "")
    opciones = [f"addr={ip}", "vers=3.0", "ro", "file_mode=0444", "dir_mode=0555"]
    if usuario:
        opciones.append(f"username={_escapar(usuario)}")
        opciones.append(f"password={_escapar(os.getenv('COMPARTIDA_CLAVE', ''))}")
        dominio = os.getenv("COMPARTIDA_DOMINIO", "")
        if dominio:
            opciones.append(f"domain={_escapar(dominio)}")
    else:
        opciones.append("guest")
    return ",".join(opciones)


def _mensaje_error(salida: str) -> str:
    texto = salida.lower()
    if "permission denied" in texto or "access denied" in texto:
        return "La cuenta configurada no tiene permiso para leer esa carpeta compartida."
    if "no such file" in texto or "not found" in texto:
        return "No existe esa carpeta compartida en el servidor."
    if "host is down" in texto or "timed out" in texto or "unreachable" in texto:
        return "No se pudo conectar con el servidor."
    if "operation not permitted" in texto:
        return "Este contenedor no tiene permiso para montar carpetas de red (revisa cap_add en Docker)."
    return (
        "No se pudo conectar a la carpeta compartida. Revisa que la dirección exista "
        "y que la cuenta configurada tenga permiso."
    )


@contextlib.contextmanager
def _bloqueo():
    """One mount at a time across processes (several workers start together)."""
    import fcntl

    Path(RAIZ_MONTAJES).mkdir(parents=True, exist_ok=True)
    with open(Path(RAIZ_MONTAJES) / ".bloqueo", "w") as archivo:
        fcntl.flock(archivo, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(archivo, fcntl.LOCK_UN)


def montar(servidor: str, recurso: str) -> PurePosixPath:
    """Mount ``//server/share`` read-only if it is not mounted yet."""
    punto = punto_montaje(servidor, recurso)
    if os.path.ismount(punto):
        return punto
    try:
        ip = socket.gethostbyname(servidor)
    except OSError as error:
        raise ErrorMontaje(f"No se encontró el servidor {servidor}.") from error
    with _bloqueo():
        if os.path.ismount(punto):
            return punto
        Path(punto).mkdir(parents=True, exist_ok=True)
        resultado = subprocess.run(
            ["mount", "-t", "cifs", "-i", f"//{servidor}/{recurso}", str(punto), "-o", _opciones(ip)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if resultado.returncode != 0:
            raise ErrorMontaje(_mensaje_error(resultado.stderr + resultado.stdout))
    return punto


def asegurar_montaje(ruta: str) -> None:
    """Mount the share behind a container path under ``/mnt/red`` (no-op otherwise)."""
    try:
        relativa = PurePosixPath(ruta).relative_to(RAIZ_MONTAJES)
    except ValueError:
        return
    if len(relativa.parts) < 2:
        return
    montar(relativa.parts[0], relativa.parts[1])


def preparar(unc: str) -> str:
    """Mount the address and return its container path; ``ErrorMontaje`` if unusable."""
    servidor, recurso, _ = partes_ruta(unc)
    montar(servidor, recurso)
    local = ruta_local(unc)
    if not os.path.isdir(local):
        raise ErrorMontaje("La carpeta no existe dentro de la carpeta compartida.")
    return local


# ---------------------------------------------------------------------------
# List and status files
# ---------------------------------------------------------------------------


def _leer_json(path: Path, defecto: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defecto
    except (OSError, ValueError):
        return defecto


def _escribir_json(path: Path, datos: Any) -> None:
    """Write through a temp file + rename so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporal = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as archivo:
            json.dump(datos, archivo, ensure_ascii=False, indent=2)
        os.replace(temporal, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporal)
        raise


def existe_lista() -> bool:
    return _archivo_lista().exists()


def leer_carpetas() -> list[dict[str, Any]]:
    datos = _leer_json(_archivo_lista(), [])
    return [c for c in datos if isinstance(c, dict) and c.get("ruta")] if isinstance(datos, list) else []


def guardar_carpetas(carpetas: list[dict[str, Any]]) -> None:
    _escribir_json(_archivo_lista(), carpetas)


def leer_estado() -> dict[str, dict[str, Any]]:
    datos = _leer_json(_archivo_estado(), {})
    return datos if isinstance(datos, dict) else {}


def guardar_estado(estado: dict[str, dict[str, Any]]) -> None:
    _escribir_json(_archivo_estado(), estado)


def raiz_de_carpeta(nombre: str) -> str | None:
    """Address of the listed shared folder SurfSense names ``nombre`` (None if none)."""
    for carpeta in leer_carpetas():
        if nombre_carpeta(carpeta["ruta"]) == nombre:
            return carpeta["ruta"]
    return None
