"""Turn a chat answer (Markdown) into a Word, Excel or printable HTML file.

The documents-only chat writes Markdown with three extras that only make sense
inside the app: citation markers ``[citation:123]``, figure links to
``/api/v1/figuras/<hash>.png "cita:123"`` and source links ``(#fuente:<path>)``.
``limpiar_markdown`` turns them into plain content first:

- citation markers are dropped;
- figure links point at the saved PNG on disk, so the file carries the image;
- source links become the document name followed by its full path.

Word and HTML go through pandoc (already in the image). The browser prints the
HTML to PDF, since the image has no PDF engine. Excel is built with openpyxl:
each Markdown table becomes a sheet, and the rest of the text goes to a
"Respuesta" sheet, one line per row.
"""

from __future__ import annotations

import io
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote

import pypandoc
from markdown_it import MarkdownIt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services.figures import FIGURES_URL_PREFIX, figure_path

FORMATOS = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "html": "text/html; charset=utf-8",
}

# Longest answer accepted, so a request cannot keep pandoc busy for long.
MAX_CARACTERES = 200_000

_CITA_RE = re.compile(r"\s?\[citation:[^\]\n]*\]")
# ![alt](/api/v1/figuras/<hash>.png "cita:123")
_FIGURA_RE = re.compile(
    r"!\[(?P<alt>[^\]\n]*)\]\("
    + re.escape(FIGURES_URL_PREFIX)
    + r'(?P<nombre>[0-9a-f]{64}\.png)(?: "[^"\n]*")?\)'
)
# [Nombre del documento](#fuente:<ruta codificada>)
_FUENTE_RE = re.compile(r"\[(?P<titulo>[^\]\n]+)\]\(#fuente:(?P<ruta>[^)\s]*)\)")
# A text line directly followed by the first item of a list.
_LISTA_PEGADA_RE = re.compile(
    r"^((?![ \t]*(?:[-*+]|\d+[.)])[ \t])[ \t]*\S[^\n]*)\n([ \t]*(?:[-*+]|\d+[.)])[ \t])",
    re.MULTILINE,
)
_NOMBRE_INVALIDO_RE =re.compile(r'[\\/:*?"<>|\r\n\t]+')

_CSS_IMPRESION = """
body { font-family: "Segoe UI", Arial, sans-serif; font-size: 11pt; line-height: 1.5;
       color: #111; max-width: 46rem; margin: 2rem auto; padding: 0 1rem; }
h1, h2, h3 { line-height: 1.25; }
img { max-width: 100%; height: auto; display: block; margin: 0.75rem 0; }
table { border-collapse: collapse; width: 100%; margin: 0.75rem 0; }
th, td { border: 1px solid #999; padding: 0.3rem 0.5rem; text-align: left; vertical-align: top; }
th { background: #eee; }
hr { border: 0; border-top: 1px solid #bbb; margin: 1.5rem 0; }
@media print { body { margin: 0; max-width: none; } a { color: inherit; text-decoration: none; } }
"""


def limpiar_markdown(markdown: str) -> str:
    """Drop citation markers and resolve figure and source links (see module doc)."""

    def _figura(match: re.Match[str]) -> str:
        path = figure_path(match.group("nombre"))
        if path is None or not path.is_file():
            return ""
        alt = match.group("alt").strip()
        return f"![{alt}]({path.resolve().as_posix()})"

    def _fuente(match: re.Match[str]) -> str:
        titulo = match.group("titulo").strip()
        ruta = unquote(match.group("ruta")).strip()
        return f"{titulo} — `{ruta}`" if ruta else titulo

    texto = _CITA_RE.sub("", markdown)
    texto = _FIGURA_RE.sub(_figura, texto)
    texto = _FUENTE_RE.sub(_fuente, texto)
    # The chat renderer accepts a list right under a paragraph ("**Fuentes:**"
    # then "- ..."); pandoc needs a blank line or it joins them into one line.
    texto = _LISTA_PEGADA_RE.sub(r"\1\n\n\2", texto)
    return texto.strip() + "\n"


def nombre_archivo(titulo: str | None, formato: str) -> str:
    base = _NOMBRE_INVALIDO_RE.sub(" ", (titulo or "").strip())
    base = re.sub(r"\s+", " ", base).strip()[:80] or "respuesta"
    return f"{base}.{formato}"


def _pandoc_args(titulo: str | None) -> list[str]:
    args = ["--standalone"]
    if titulo:
        args += ["--metadata", f"title={titulo}"]
    return args


def a_docx(markdown: str, titulo: str | None = None) -> bytes:
    with tempfile.TemporaryDirectory() as carpeta:
        salida = Path(carpeta) / "respuesta.docx"
        pypandoc.convert_text(
            markdown,
            "docx",
            format="markdown",
            outputfile=str(salida),
            extra_args=_pandoc_args(titulo),
        )
        return salida.read_bytes()


def a_html(markdown: str, titulo: str | None = None) -> bytes:
    """Self-contained HTML (images embedded) for the browser to print as PDF."""
    args = _pandoc_args(titulo) + ["--embed-resources"]
    with tempfile.TemporaryDirectory() as carpeta:
        css = Path(carpeta) / "impresion.css"
        css.write_text(_CSS_IMPRESION, encoding="utf-8")
        args += ["--css", str(css)]
        if not titulo:
            # pandoc warns and falls back to the file name without a title.
            args += ["--metadata", "pagetitle=Respuesta"]
        html = pypandoc.convert_text(markdown, "html5", format="markdown", extra_args=args)
    return html.encode("utf-8")


def _texto_inline(token) -> str:
    """Plain text of an inline token (bold, links and code reduced to text)."""
    partes: list[str] = []
    for hijo in token.children or []:
        if hijo.type in {"text", "code_inline"}:
            partes.append(hijo.content)
        elif hijo.type in {"softbreak", "hardbreak"}:
            partes.append(" ")
        elif hijo.type == "image":
            partes.append(f"[Imagen: {hijo.content}]" if hijo.content else "[Imagen]")
    return "".join(partes).strip()


def _extraer(markdown: str) -> tuple[list[list[list[str]]], list[str]]:
    """Markdown tables (rows of cells) and the remaining text lines, in order."""
    tokens = MarkdownIt("commonmark").enable("table").parse(markdown)
    tablas: list[list[list[str]]] = []
    lineas: list[str] = []
    tabla: list[list[str]] | None = None
    fila: list[str] | None = None
    prefijo = ""
    for token in tokens:
        if token.type == "table_open":
            tabla = []
        elif token.type == "table_close":
            if tabla:
                tablas.append(tabla)
                lineas.append(f"(Ver hoja «Tabla {len(tablas)}»)")
            tabla = None
        elif token.type == "tr_open":
            fila = []
        elif token.type == "tr_close" and tabla is not None and fila is not None:
            tabla.append(fila)
            fila = None
        elif token.type == "list_item_open":
            prefijo = "• "
        elif token.type == "heading_open":
            prefijo = ""
        elif token.type == "inline":
            texto = _texto_inline(token)
            if fila is not None:
                fila.append(texto)
            elif texto:
                lineas.append(prefijo + texto)
                prefijo = ""
    return tablas, lineas


def _ajustar_columnas(hoja, maximo: int = 60) -> None:
    for columna in hoja.columns:
        largo = max((len(str(celda.value or "")) for celda in columna), default=0)
        hoja.column_dimensions[get_column_letter(columna[0].column)].width = min(
            max(largo + 2, 10), maximo
        )


def a_xlsx(markdown: str, titulo: str | None = None) -> bytes:
    tablas, lineas = _extraer(markdown)
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Respuesta"
    if titulo:
        hoja.append([titulo])
        hoja["A1"].font = Font(bold=True, size=13)
        hoja.append([])
    for linea in lineas:
        hoja.append([linea])
    hoja.column_dimensions["A"].width = 110
    for fila in hoja.iter_rows():
        for celda in fila:
            celda.alignment = Alignment(wrap_text=True, vertical="top")

    encabezado = PatternFill("solid", fgColor="DDDDDD")
    for numero, tabla in enumerate(tablas, start=1):
        hoja_tabla = libro.create_sheet(f"Tabla {numero}")
        for fila in tabla:
            hoja_tabla.append(fila)
        for celda in hoja_tabla[1]:
            celda.font = Font(bold=True)
            celda.fill = encabezado
        for fila in hoja_tabla.iter_rows():
            for celda in fila:
                celda.alignment = Alignment(wrap_text=True, vertical="top")
        hoja_tabla.freeze_panes = "A2"
        _ajustar_columnas(hoja_tabla)

    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


def exportar(markdown: str, formato: str, titulo: str | None = None) -> bytes:
    """Bytes of the answer in ``formato`` (one of ``FORMATOS``)."""
    limpio = limpiar_markdown(markdown)
    if formato == "docx":
        return a_docx(limpio, titulo)
    if formato == "xlsx":
        return a_xlsx(limpio, titulo)
    if formato == "html":
        return a_html(limpio, titulo)
    raise ValueError(f"Formato no soportado: {formato}")
