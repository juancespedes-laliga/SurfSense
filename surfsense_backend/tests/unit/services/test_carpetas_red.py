"""Shared folders added by address: parsing, container paths and the list file."""

from __future__ import annotations

import pytest

from app.services import carpetas_red as c

pytestmark = pytest.mark.unit

B = "\\"
CALIDAD = B * 2 + B.join(["160.1.1.230", "Calidad", "Manuales"])


@pytest.mark.parametrize(
    "texto",
    [
        CALIDAD,
        f'  "{CALIDAD}\\"  ',
        "//160.1.1.230/Calidad/Manuales",
        "smb://160.1.1.230/Calidad/Manuales/",
        B * 2 + "160.1.1.230" + B * 2 + "Calidad" + B + "Manuales",
    ],
)
def test_normalizar_acepta_las_formas_habituales(texto):
    assert c.normalizar_ruta(texto) == CALIDAD


@pytest.mark.parametrize(
    "texto",
    [
        "",
        "C:" + B + "Documentos",
        B * 2 + "160.1.1.230",
        B * 2 + "160.1.1.230" + B + "Calidad" + B + ".." + B + "Otra",
        B * 2 + "servidor con espacios" + B + "Calidad",
        B * 2 + "160.1.1.230" + B + "Cal*dad",
    ],
)
def test_normalizar_rechaza_lo_que_no_es_una_direccion(texto):
    with pytest.raises(ValueError):
        c.normalizar_ruta(texto)


def test_ruta_local_y_nombre():
    assert c.partes_ruta(CALIDAD) == ("160.1.1.230", "Calidad", ["Manuales"])
    assert c.ruta_local(CALIDAD) == "/mnt/red/160.1.1.230/Calidad/Manuales"
    assert c.nombre_carpeta(CALIDAD) == "Manuales"


def test_asegurar_montaje_ignora_rutas_fuera_de_la_red(monkeypatch):
    llamadas = []
    monkeypatch.setattr(c, "montar", lambda *a: llamadas.append(a))

    c.asegurar_montaje("/app/.local_object_store/archivo.pdf")
    c.asegurar_montaje("/mnt/red/160.1.1.230")
    c.asegurar_montaje("/mnt/red/160.1.1.230/Calidad/Manuales/archivo.pdf")

    assert llamadas == [("160.1.1.230", "Calidad")]


def test_opciones_escapan_comas_y_usan_la_cuenta(monkeypatch):
    monkeypatch.setenv("COMPARTIDA_USUARIO", "juan")
    monkeypatch.setenv("COMPARTIDA_CLAVE", "a,b")
    monkeypatch.setenv("COMPARTIDA_DOMINIO", "LIGARDA")

    opciones = c._opciones("160.1.1.230").split(",")

    assert "addr=160.1.1.230" in opciones
    assert "ro" in opciones
    assert "username=juan" in opciones
    assert "domain=LIGARDA" in opciones
    assert "password=a,,b" in c._opciones("160.1.1.230")


def test_lista_y_estado_en_disco(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_STORAGE_LOCAL_PATH", str(tmp_path))
    assert not c.existe_lista()
    assert c.leer_carpetas() == []

    c.guardar_carpetas([{"ruta": CALIDAD, "workspace_id": 1, "user_id": "u"}])
    c.guardar_estado({CALIDAD: {"estado": "al_dia"}})

    assert c.existe_lista()
    assert c.leer_carpetas()[0]["ruta"] == CALIDAD
    assert c.leer_estado()[CALIDAD]["estado"] == "al_dia"
    assert c.raiz_de_carpeta("Manuales") == CALIDAD
    assert c.raiz_de_carpeta("Otra") is None


def test_lista_danada_se_lee_como_vacia(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_STORAGE_LOCAL_PATH", str(tmp_path))
    (tmp_path / "carpetas_red.json").write_text("{no es json", encoding="utf-8")
    assert c.leer_carpetas() == []
