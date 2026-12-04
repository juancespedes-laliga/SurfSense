"""Chat answers exported as Word, Excel and printable HTML."""

from __future__ import annotations

import io

import docx
import openpyxl
import pytest

from app.services import exportar as modulo
from app.services.exportar import exportar, limpiar_markdown, nombre_archivo

pytestmark = pytest.mark.unit

_HASH = "a" * 64
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01"
    b"\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)

_RESPUESTA = f"""Las actividades son [citation:144888][citation:144891]:

| **Actividad** | **Responsable** |
|---|---|
| Se verifica contenido | Auxiliar |
| Se almacena | Regente |

![Figura 1](/api/v1/figuras/{_HASH}.png "cita:149046")

---
**Fuentes:**
- [SIGIN16 INSTRUCTIVO.docx](#fuente:%5C%5Cservidor%5CCalidad%5CSIGIN16%20INSTRUCTIVO.docx)
"""


@pytest.fixture(autouse=True)
def figura_guardada(tmp_path, monkeypatch):
    (tmp_path / f"{_HASH}.png").write_bytes(_PNG)
    monkeypatch.setattr(
        modulo,
        "figure_path",
        lambda nombre: tmp_path / nombre if nombre == f"{_HASH}.png" else None,
    )


def test_limpiar_quita_citas_y_resuelve_figuras_y_fuentes(tmp_path):
    limpio = limpiar_markdown(_RESPUESTA)

    assert "[citation:" not in limpio
    assert "/api/v1/figuras/" not in limpio
    assert f"![Figura 1]({(tmp_path / f'{_HASH}.png').resolve().as_posix()})" in limpio
    assert "SIGIN16 INSTRUCTIVO.docx — `\\\\servidor\\Calidad\\SIGIN16 INSTRUCTIVO.docx`" in limpio
    # pandoc needs the blank line to read the list as a list.
    assert "**Fuentes:**\n\n- " in limpio


def test_figura_que_no_existe_se_omite():
    limpio = limpiar_markdown(f"Texto\n\n![X](/api/v1/figuras/{'b' * 64}.png)\n")
    assert limpio == "Texto\n"


def test_docx_lleva_tabla_imagen_y_fuente():
    documento = docx.Document(io.BytesIO(exportar(_RESPUESTA, "docx", "Ruta de insumos")))
    textos = [p.text for p in documento.paragraphs if p.text]

    assert textos[0] == "Ruta de insumos"
    assert "Las actividades son:" in textos
    assert any("SIGIN16 INSTRUCTIVO.docx —" in t for t in textos)
    assert len(documento.tables) == 1
    assert [c.text for c in documento.tables[0].rows[2].cells] == ["Se almacena", "Regente"]
    assert len(documento.inline_shapes) == 1


def test_xlsx_pone_cada_tabla_en_su_hoja():
    libro = openpyxl.load_workbook(io.BytesIO(exportar(_RESPUESTA, "xlsx", "Ruta")))

    assert libro.sheetnames == ["Respuesta", "Tabla 1"]
    filas = list(libro["Tabla 1"].iter_rows(values_only=True))
    assert filas == [
        ("Actividad", "Responsable"),
        ("Se verifica contenido", "Auxiliar"),
        ("Se almacena", "Regente"),
    ]
    respuesta = [fila[0] for fila in libro["Respuesta"].iter_rows(values_only=True)]
    assert "Las actividades son:" in respuesta
    assert "(Ver hoja «Tabla 1»)" in respuesta


def test_html_embebe_la_imagen():
    html = exportar(_RESPUESTA, "html", "Ruta").decode("utf-8")

    assert "data:image/png;base64" in html
    assert "<table" in html
    assert "citation" not in html


def test_formato_desconocido():
    with pytest.raises(ValueError):
        exportar("hola", "pptx")


def test_nombre_archivo():
    assert nombre_archivo('¿Qué es "esto"? / otro', "docx") == "¿Qué es esto otro.docx"
    assert nombre_archivo("", "xlsx") == "respuesta.xlsx"
