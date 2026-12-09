import pytest

from app.agents.chat.documents_only.figures import (
    caption_matches,
    figures_for_answer,
    ocr_texts,
    is_image_request,
    related_figures,
    requested_figures,
)

pytestmark = pytest.mark.unit

_HASH = "a" * 64
_FIG6 = (
    "![Figura 6. Algoritmo de obstrucción de de la vía aérea por cuerpo extraño "
    f"en adultos.](/api/v1/figuras/{_HASH}.png)"
)
_GENERIC = f"![Figura](/api/v1/figuras/{'b' * 64}.png)"
_CHOKING = (
    "Para adultos con casos graves de obstrucción de la vía aérea por cuerpo "
    "extraño, se deben realizar ciclos repetidos de 5 golpes en la espalda."
)
_CONTEXT = (
    "<retrieved_context>\n<document>\n"
    f"  [3] {_CHOKING}\n"
    "  [4] Lávese las manos antes de tocar al paciente.\n"
    "</document>\n</retrieved_context>"
)


def test_caption_about_the_cited_text_matches():
    assert caption_matches(_FIG6, _CHOKING)


def test_caption_about_another_topic_does_not_match():
    assert not caption_matches(_FIG6, "Lávese las manos antes de tocar al paciente.")


def test_generic_caption_never_matches():
    assert not caption_matches(_GENERIC, _CHOKING + " figura")


def test_candidate_figure_is_attached_when_its_caption_matches_the_citation():
    assert figures_for_answer("Realice 5 golpes [3].", _CONTEXT, [_GENERIC, _FIG6]) == [
        _FIG6
    ]


def test_candidate_figure_is_not_attached_for_an_unrelated_citation():
    assert figures_for_answer("Lave sus manos [4].", _CONTEXT, [_FIG6]) == []


# A team chart pasted as an image: Docling gives it no caption ("Figura"),
# only the OCR text printed right before the link, in uppercase without accents.
_TEAM = f"![Figura](/api/v1/figuras/{'c' * 64}.png)"
_TEAM_CHUNK = (
    "La estructura del equipo será la siguiente para cada uno de los servicios:\n\n"
    "Texto en la imagen:\nEQUIPO CODIGO AZUL\n4\n2\n1\n5\n3\n6\n\n"
    f"{_TEAM}\n\n"
    "Texto en la imagen:\n1\nMédico\n2\nVentilación\n\n"
    f"{_GENERIC}\n"
)
_TEAM_CONTEXT = (
    "<retrieved_context>\n<document>\n"
    "  [7] La conformación del « **Equipo código azul / RCP** » se hace para "
    "cada servicio.\n"
    "</document>\n</retrieved_context>"
)


def test_ocr_text_is_paired_with_the_figure_that_follows_it():
    ocr = ocr_texts(_TEAM_CHUNK)
    assert ocr[_TEAM] == "EQUIPO CODIGO AZUL 4 2 1 5 3 6"
    assert ocr[_GENERIC] == "1 Médico 2 Ventilación"


def test_generic_caption_matches_through_its_ocr_text_ignoring_accents():
    cited = "La conformación del Equipo código azul se hace para cada servicio."
    assert caption_matches(_TEAM, cited, "EQUIPO CODIGO AZUL 4 2 1")


def test_candidate_with_ocr_text_is_attached_to_the_answer():
    ocr = ocr_texts(_TEAM_CHUNK)
    answer = "El equipo código azul se conforma por servicio [7]."
    assert figures_for_answer(answer, _TEAM_CONTEXT, [_TEAM], ocr) == [_TEAM]


def test_ocr_text_on_another_topic_does_not_match():
    assert not caption_matches(_TEAM, _CHOKING, "EQUIPO CODIGO AZUL")


def test_related_figures_come_from_cited_documents_only():
    near, other = f"![Figura](/api/v1/figuras/{'d' * 64}.png)", _FIG6
    docs = {near: [83, 4, 0], other: [12, 1, 0]}
    assert related_figures([other, near], [], "texto", docs, {83}) == [near]


def test_related_figures_skip_the_ones_already_shown():
    docs = {_TEAM: [83, 5, 0]}
    assert related_figures([_TEAM], [_TEAM], "texto", docs, {83}) == []


def test_asking_for_a_picture_is_an_image_request():
    assert is_image_request("muéstrame la imagen de los pasos de higiene de manos")
    assert is_image_request("¿Hay un diagrama del código azul?")
    assert not is_image_request("¿Cuáles son los 5 momentos?")


def test_requested_figures_come_from_the_closest_document_in_reading_order():
    step2 = f"![Figura](/api/v1/figuras/{'e' * 64}.png)"
    step1 = f"![Figura](/api/v1/figuras/{'f' * 64}.png)"
    other = f"![Figura](/api/v1/figuras/{'0' * 64}.png)"
    places = {step2: [84, 35, 0], other: [49, 58, 0], step1: [84, 34, 0]}
    figures, document_id = requested_figures([step2, other, step1], places, [])
    assert document_id == 84
    assert figures == [step1, step2]
