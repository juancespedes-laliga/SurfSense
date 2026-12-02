import pytest

from app.agents.chat.documents_only.figures import caption_matches, figures_for_answer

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
