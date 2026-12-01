"""OCR'd text of pictures in Office files is attached as picture captions."""

import pytest
from docling_core.types.doc import DoclingDocument, ImageRef
from PIL import Image

from app.services import docling_service as mod

pytestmark = pytest.mark.unit


def _doc_with_picture(width: int, height: int) -> DoclingDocument:
    doc = DoclingDocument(name="test")
    doc.add_heading(text="7.5 Por qué cumplir con los 5 momentos")
    image = Image.new("RGB", (width, height), "white")
    doc.add_picture(image=ImageRef.from_pil(image, dpi=72))
    doc.add_text(label="text", text="Texto siguiente.")
    return doc


def test_text_lands_under_heading_where_the_image_was(monkeypatch):
    monkeypatch.setattr(
        mod,
        "_ocr_lines",
        lambda _image: ["ANTES DE TOCAR AL PACIENTE", "¿CUÁNDO? Lávese las manos"],
    )
    doc = _doc_with_picture(800, 300)

    assert mod.add_image_text_captions(doc, "doc.docx") == 1

    md = doc.export_to_markdown()
    heading = md.index("7.5 Por qué")
    ocr = md.index("ANTES DE TOCAR AL PACIENTE")
    after = md.index("Texto siguiente.")
    assert heading < ocr < after
    assert mod._OCR_CAPTION_PREFIX in md


def test_small_images_are_not_ocrd(monkeypatch):
    calls = []
    monkeypatch.setattr(mod, "_ocr_lines", lambda image: calls.append(image) or [])
    doc = _doc_with_picture(100, 90)

    assert mod.add_image_text_captions(doc, "doc.docx") == 0
    assert calls == []


def test_images_with_too_little_text_get_no_caption(monkeypatch):
    monkeypatch.setattr(mod, "_ocr_lines", lambda _image: ["1", "C"])
    doc = _doc_with_picture(800, 300)

    assert mod.add_image_text_captions(doc, "doc.docx") == 0
    assert mod._OCR_CAPTION_PREFIX not in doc.export_to_markdown()


def test_ocr_failure_leaves_document_intact(monkeypatch):
    def _boom(_image):
        raise RuntimeError("ocr broke")

    monkeypatch.setattr(mod, "_ocr_lines", _boom)
    doc = _doc_with_picture(800, 300)

    assert mod.add_image_text_captions(doc, "doc.docx") == 0
    assert "Texto siguiente." in doc.export_to_markdown()


def test_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("DOCLING_IMAGE_OCR", "false")
    assert mod._image_ocr_enabled() is False
    monkeypatch.setenv("DOCLING_IMAGE_OCR", "true")
    assert mod._image_ocr_enabled() is True
