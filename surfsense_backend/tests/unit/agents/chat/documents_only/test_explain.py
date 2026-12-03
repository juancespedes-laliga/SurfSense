import pytest

from app.agents.chat.documents_only.explain import (
    GENERAL_NOTE,
    NOT_COVERED,
    SECTION_MARKER,
    compose,
    is_explanation_request,
    safe_general_text,
    split_sections,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "question",
    [
        "explícame qué es la hepatitis B",
        "¿qué significa evento adverso?",
        "¿por qué se dan golpes en la espalda?",
        "no entiendo lo de los 5 momentos",
        "dímelo en palabras sencillas",
    ],
)
def test_explanation_requests_are_detected(question):
    assert is_explanation_request(question)


@pytest.mark.parametrize(
    "question", ["¿cuándo me debo lavar las manos?", "¿qué es un evento adverso?"]
)
def test_plain_questions_are_not_explanation_requests(question):
    assert not is_explanation_request(question)


def test_sections_split_on_the_marker():
    docs, general = split_sections(f"Dicen esto [1].\n{SECTION_MARKER}\nEs un virus.")
    assert (docs, general) == ("Dicen esto [1].", "Es un virus.")


def test_no_marker_means_no_general_part():
    assert split_sections("Dicen esto [1].") == ("Dicen esto [1].", "")


def test_general_part_drops_steps_doses_and_citations():
    text = (
        "La diabetes afecta el azúcar en sangre [3]. Se trata con 500 mg cada 8 horas.\n"
        "1. Mida la glucosa.\n"
        "Es una enfermedad crónica."
    )
    assert safe_general_text(text) == (
        "La diabetes afecta el azúcar en sangre.\nEs una enfermedad crónica."
    )


def test_general_part_drops_stray_markers_and_dangling_lead_ins():
    text = (
        "Los pasos implican varios elementos clave:\n\n"
        "EXPLICACION GENERAL\n"
        "Cuando alguien se atraganta, actuar rápido salva vidas."
    )
    assert safe_general_text(text) == (
        "Cuando alguien se atraganta, actuar rápido salva vidas."
    )


def test_compose_marks_the_general_part():
    out = compose("Dicen esto [1].", "Es un virus.", covered=True)
    assert out.startswith("**Según tus documentos**")
    assert f"**Explicación adicional**\n\n{GENERAL_NOTE}\n\nEs un virus." in out


def test_compose_when_documents_do_not_cover_the_topic():
    out = compose("", "Es una enfermedad crónica.", covered=False)
    assert out.startswith(NOT_COVERED)
    assert f"**Explicación general**\n\n{GENERAL_NOTE}" in out
