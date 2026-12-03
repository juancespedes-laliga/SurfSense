import pytest

from app.agents.chat.documents_only.grounding import NOT_IN_DOCUMENTS, ground_answer

pytestmark = pytest.mark.unit

_CONTEXT = (
    "<retrieved_context>\n<document>\n"
    "  [7] Para adultos con casos graves de obstrucción de la vía aérea por cuerpo\n"
    "      extraño, se deben realizar ciclos repetidos de 5 golpes en la espalda\n"
    "      seguidos de 5 compresiones abdominales hasta que se expulse el objeto.\n"
    "  [8] Active el sistema de respuesta a emergencias si la obstrucción es grave.\n"
    "</document>\n</retrieved_context>"
)


def test_supported_answer_is_kept_whole():
    answer = (
        "Realice ciclos repetidos de 5 golpes en la espalda seguidos de 5 "
        "compresiones abdominales hasta que se expulse el objeto [7]. Active el "
        "sistema de respuesta a emergencias si la obstrucción es grave [8]."
    )
    assert ground_answer(answer, _CONTEXT) == (answer, 0)


def test_invented_steps_are_dropped():
    answer = (
        "Realice ciclos repetidos de 5 golpes en la espalda seguidos de 5 "
        "compresiones abdominales [7].\n\n"
        "Para un bebé, incline la cabeza hacia abajo y déle golpecitos suaves "
        "entre los omoplatos con dos dedos."
    )
    text, dropped = ground_answer(answer, _CONTEXT)
    assert dropped == 1
    assert "omoplatos" not in text
    assert "[7]" in text


def test_lead_in_of_a_fully_dropped_list_goes_too():
    answer = (
        "Para los niños, realice los siguientes pasos:\n"
        "1. Incline ligeramente la cabeza del niño hacia abajo.\n"
        "2. Desplace el objeto obstructor con un dedo si puede verlo."
    )
    assert ground_answer(answer, _CONTEXT)[0] == NOT_IN_DOCUMENTS


def test_honest_absence_statement_survives():
    answer = (
        "Los documentos no describen el procedimiento para niños. Para niños, "
        "presione suavemente el pecho con dos dedos varias veces."
    )
    text, dropped = ground_answer(answer, _CONTEXT)
    assert dropped == 1
    assert text == "Los documentos no describen el procedimiento para niños."


def test_no_excerpts_means_nothing_can_be_backed():
    assert ground_answer("Haga cinco compresiones torácicas rápidas.", None)[0] == (
        NOT_IN_DOCUMENTS
    )
