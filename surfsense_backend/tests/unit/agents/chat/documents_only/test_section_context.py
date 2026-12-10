"""Tests for labelling excerpts with their section and adding sibling sections."""

from __future__ import annotations

import pytest

from app.agents.chat.documents_only import section_context
from app.agents.chat.multi_agent_chat.shared.retrieval.models import ChunkHit

pytestmark = pytest.mark.unit

_PAGE_HEADER = "## PROTOCOLO DE CÓDIGO AZUL CENTRO ONCOLÓGICO\n\n## SISTEMAS INTEGRADOS DE GESTIÓN\n\n"

# Shape of SIGPT39: each service heading sits at the end of the previous chunk.
_ROWS = [
    (19, "- No debe abandonar la asignación.\n\n## 4.3. Conformación del equipo código azul / RCP"),
    (20, "La estructura del equipo será la siguiente para cada uno de los servicios:"),
    (21, _PAGE_HEADER + "## EQUIPO CODIGO AZUL"),
    (22, "- 4.3.1. Sede Dosquebradas, Servicio de Radioterapia.\n\n- Líder del equipo: Médico"),
    (23, _PAGE_HEADER + "- Compresiones torácicas: Tecnólogo 1"),
    (24, "- Documentación: Tecnólogo 2\n\n## 4.3.2. Sede Dosquebradas, Servicio de Resonancia"),
    (25, "- Líder del equipo: Médico\n- Compresiones torácicas: Tecnólogo resonador"),
    (26, "## 4.3.3. Sede Dosquebradas, PET/CT\n\n- Líder del equipo: Médico nuclear"),
    (27, "- Documentación: Físico Médico\n\n## Nota:\n\nRemisión según SIGIN21"),
    (28, "## 5. FUNCIONES DE LOS INTEGRANTES\n\n- Puede intercambiar funciones."),
]


def _chunk(position: int) -> ChunkHit:
    content = dict(_ROWS)[position]
    return ChunkHit(chunk_id=position, content=content, position=position, score=1.0)


def test_repeated_page_headers_are_not_headings():
    texts = [h.text for h in section_context.outline(_ROWS)]
    assert not any("SISTEMAS INTEGRADOS" in text for text in texts)
    assert not any("PROTOCOLO DE CÓDIGO AZUL" in text for text in texts)


def test_chunk_after_a_trailing_heading_is_labelled_with_it():
    headings = section_context.outline(_ROWS)
    label = section_context.label_for(headings, _chunk(25))
    assert label is not None and "Resonancia" in label


def test_trailing_heading_does_not_relabel_its_own_chunk():
    headings = section_context.outline(_ROWS)
    label = section_context.label_for(headings, _chunk(24))
    assert label is not None and "Radioterapia" in label


def test_list_item_heading_counts_as_section():
    headings = section_context.outline(_ROWS)
    label = section_context.label_for(headings, _chunk(23))
    assert label is not None and "4.3.1" in label


def test_short_heading_gets_its_parent():
    rows = [(1, "## 2. Adultos y niños del servicio de hospitalización"), (2, "## 2.1. Niños"), (3, "- dosis")]
    headings = section_context.outline(rows)
    label = section_context.label_for(headings, ChunkHit(3, "- dosis", 3, 1.0))
    assert label == "(Sección: 2. Adultos y niños del servicio de hospitalización › 2.1. Niños)"


def test_matches_in_two_subsections_span_all_siblings():
    headings = section_context.outline(_ROWS)
    assert section_context.sibling_span(headings, [25, 26]) == (22, 27)


def test_matches_in_one_subsection_add_nothing():
    headings = section_context.outline(_ROWS)
    assert section_context.sibling_span(headings, [25]) is None


def test_numbered_steps_are_not_headings():
    rows = [(1, "1. Lavarse las manos\n2. Secarse")]
    assert section_context.outline(rows) == []
