"""Figures (pictures) from parsed documents, kept so the chat can show them.

Docling exports every picture as a bare ``<!-- image -->`` placeholder, so a
flowchart or a table pasted as an image never reaches the user, only the OCR
text next to it. Here each picture big enough to matter is saved as a PNG named
by its content hash, and its placeholder becomes a Markdown image pointing at
``/api/v1/figuras/<hash>.png`` (served by ``app.routes.figures_routes``).

The link travels with the chunk text, so a cited excerpt carries its figure and
the documents-only chat can attach it to the answer.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FIGURES_URL_PREFIX = "/api/v1/figuras/"
FIGURE_NAME_RE = re.compile(r"^[0-9a-f]{64}\.png$")
# A Markdown image that points at a saved figure.
# (An optional title, e.g. ``"cita:123"`` added by the chat, is accepted.)
FIGURE_MARKDOWN_RE = re.compile(
    r"!\[[^\]\n]*\]\("
    + re.escape(FIGURES_URL_PREFIX)
    + r'[0-9a-f]{64}\.png(?: "[^"\n]*")?\)'
)

_PLACEHOLDER = "<!-- image -->"
# Icons, bullets, logos and decorations are not worth showing.
_MIN_SIDE_PX = 120
_MIN_AREA_PX = 40_000
# Larger pictures are scaled down: enough to read a flowchart, small on disk.
_MAX_SIDE_PX = 1600
_ALT_MAX_CHARS = 150
# PDF pages holding a figure are rendered at 2x (144 dpi): flowchart text stays
# readable.
_PDF_SCALE = 2.0
# Captions added by the Office OCR pass are text dumps, not figure titles.
_OCR_CAPTION_PREFIX = "Texto en la imagen:"


def figures_enabled() -> bool:
    return os.getenv("DOCLING_FIGURES", "true").strip().lower() != "false"


def figures_dir() -> Path:
    root = os.getenv("FILE_STORAGE_LOCAL_PATH") or ".local_object_store"
    return Path(root) / "figuras"


def figure_path(name: str) -> Path | None:
    """Path of a saved figure, or ``None`` for a name that is not one."""
    if not FIGURE_NAME_RE.match(name):
        return None
    return figures_dir() / name


def _save_png(image: Any) -> str:
    image = image.convert("RGB") if image.mode not in ("RGB", "L") else image
    if max(image.size) > _MAX_SIDE_PX:
        image = image.copy()
        image.thumbnail((_MAX_SIDE_PX, _MAX_SIDE_PX))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    data = buffer.getvalue()
    name = f"{hashlib.sha256(data).hexdigest()}.png"
    target = figures_dir() / name
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    return name


def _alt_text(picture: Any, document: Any) -> str:
    captions = []
    for ref in getattr(picture, "captions", []) or []:
        try:
            text = ref.resolve(document).text
        except Exception:
            continue
        if text and not text.startswith(_OCR_CAPTION_PREFIX):
            captions.append(text)
    alt = " ".join(" ".join(captions).split()) or "Figura"
    alt = alt.replace("[", "(").replace("]", ")")
    return alt[:_ALT_MAX_CHARS].rstrip()


class _PdfPages:
    """Renders PDF pages on demand, only those that hold a picture.

    Docling could crop pictures itself (``generate_picture_images``), but that
    renders every page at high resolution and slows down every PDF. Here a
    page is rendered once, the first time one of its pictures needs it.
    """

    def __init__(self, source_path: str | None) -> None:
        self._path = source_path
        self._pdf: Any = None
        self._pages: dict[int, Any] = {}

    def crop(self, picture: Any, document: Any) -> Any:
        if not self._path or not str(self._path).lower().endswith(".pdf"):
            return None
        prov = (getattr(picture, "prov", None) or [None])[0]
        if prov is None:
            return None
        page_no = prov.page_no
        page_size = document.pages[page_no].size
        if page_no not in self._pages:
            if self._pdf is None:
                import pypdfium2 as pdfium

                self._pdf = pdfium.PdfDocument(self._path)
            self._pages[page_no] = (
                self._pdf[page_no - 1].render(scale=_PDF_SCALE).to_pil()
            )
        page_image = self._pages[page_no]
        box = prov.bbox.to_top_left_origin(page_height=page_size.height)
        # Docling's page size and the render share PDF points.
        sx = page_image.width / page_size.width
        sy = page_image.height / page_size.height
        return page_image.crop(
            (
                max(0, int(box.l * sx)),
                max(0, int(box.t * sy)),
                min(page_image.width, int(box.r * sx)),
                min(page_image.height, int(box.b * sy)),
            )
        )

    def close(self) -> None:
        self._pages.clear()
        if self._pdf is not None:
            self._pdf.close()
            self._pdf = None


def _figure_markdown(picture: Any, document: Any, pdf_pages: _PdfPages) -> str | None:
    image = picture.get_image(document)
    if image is None:
        image = pdf_pages.crop(picture, document)
    if image is None:
        return None
    width, height = image.size
    if min(width, height) < _MIN_SIDE_PX or width * height < _MIN_AREA_PX:
        return None
    name = _save_png(image)
    return f"![{_alt_text(picture, document)}]({FIGURES_URL_PREFIX}{name})"


def insert_figures(
    document: Any,
    markdown: str,
    filename: str = "",
    *,
    source_path: str | None = None,
) -> str:
    """Replace each ``<!-- image -->`` placeholder with its saved figure.

    Placeholders follow the pictures' document order. When the counts differ
    (a Docling version that exports pictures differently) nothing is replaced,
    so a figure can never land next to the wrong text. Best-effort: a picture
    that cannot be saved keeps its placeholder.
    """
    from docling_core.types.doc import PictureItem

    pictures = [
        item
        for item, _level in document.iterate_items()
        if isinstance(item, PictureItem)
    ]
    if not pictures or markdown.count(_PLACEHOLDER) != len(pictures):
        if pictures:
            logger.info(
                "Figures skipped for %s: %d pictures, %d placeholders",
                filename,
                len(pictures),
                markdown.count(_PLACEHOLDER),
            )
        return markdown

    replacements: list[str] = []
    pdf_pages = _PdfPages(source_path)
    try:
        for picture in pictures:
            try:
                replacements.append(
                    _figure_markdown(picture, document, pdf_pages) or _PLACEHOLDER
                )
            except Exception as e:
                logger.warning("Figure not saved for a picture in %s: %s", filename, e)
                replacements.append(_PLACEHOLDER)
    finally:
        pdf_pages.close()

    pieces = markdown.split(_PLACEHOLDER)
    out = [pieces[0]]
    for replacement, piece in zip(replacements, pieces[1:], strict=True):
        out.append(replacement)
        out.append(piece)
    saved = sum(r != _PLACEHOLDER for r in replacements)
    if saved:
        logger.info("Figures: saved %d of %d picture(s) in %s", saved, len(pictures), filename)
    return "".join(out)


def strip_figures(text: str) -> str:
    """Drop figure links, e.g. from chat history sent back to the model."""
    return FIGURE_MARKDOWN_RE.sub("", text)


__all__ = [
    "FIGURES_URL_PREFIX",
    "FIGURE_MARKDOWN_RE",
    "figure_path",
    "figures_enabled",
    "insert_figures",
    "strip_figures",
]
