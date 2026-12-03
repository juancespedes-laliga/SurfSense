"""Tests for how the documents-only chat reads the user's questions."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.chat.documents_only.answer import _history, missing_groups
from app.agents.chat.documents_only.retrieve import (
    _search_query,
    is_follow_up,
    latest_question,
)
from app.agents.chat.documents_only.switch import documents_only_enabled

pytestmark = pytest.mark.unit


def test_latest_question_drops_mention_paths_and_speaker_prefix():
    message = HumanMessage(
        content="**[Ana]:** `/documents/manual.pdf` ¿Cuáles son los módulos?"
    )
    assert latest_question([message]) == "¿Cuáles son los módulos?"


def test_latest_question_reads_wrapped_query_and_text_parts():
    message = HumanMessage(
        content=[
            {"type": "text", "text": "<ctx/>\n\n<user_query>¿Quién?</user_query>"},
            {"type": "image_url", "image_url": {"url": "data:"}},
        ]
    )
    assert latest_question([message]) == "¿Quién?"


def test_search_query_adds_previous_question_for_follow_ups():
    messages = [
        HumanMessage(content="¿Quién fundó Café El Mirador?"),
        AIMessage(content="Laura Restrepo [1]."),
        HumanMessage(content="¿En qué parte?"),
    ]
    assert _search_query(messages) == "¿Quién fundó Café El Mirador? ¿En qué parte?"


def test_search_query_keeps_a_full_new_question_on_its_own():
    """A new topic must not be searched together with the previous question."""
    messages = [
        HumanMessage(content="¿Cuáles son los cinco momentos de higiene de manos?"),
        AIMessage(content="1. Antes del contacto con el paciente [1]."),
        HumanMessage(
            content="puedo tocarme la piel por ejemplo el cuello mio en una cirugia?"
        ),
    ]
    assert (
        _search_query(messages)
        == "puedo tocarme la piel por ejemplo el cuello mio en una cirugia?"
    )


def test_history_keeps_only_prior_text_turns():
    messages = [
        HumanMessage(content="`/documents/a.pdf` hola"),
        AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "1"}]),
        ToolMessage(content="raw", tool_call_id="1"),
        AIMessage(content="respuesta"),
        HumanMessage(content="siguiente"),
    ]
    assert [m.content for m in _history(messages)] == ["hola", "respuesta"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("TRUE", True),
        ("on", True),
        ("false", False),
        ("", False),
    ],
)
def test_switch(monkeypatch, value, expected):
    monkeypatch.setenv("SURFSENSE_DOCUMENTS_ONLY_CHAT", value)
    assert documents_only_enabled() is expected


@pytest.mark.parametrize(
    "question",
    [
        "que cosa no puedo olvidar sobre eso?",
        "que es muy importante en esto y no puedo olvidar?",
        "y como seria en niños?",
        "¿En qué parte?",
    ],
)
def test_questions_that_lean_on_the_previous_turn_are_follow_ups(question):
    assert is_follow_up(question)


@pytest.mark.parametrize(
    "question",
    [
        "si no soy medico puedo decidir sobre el diagnostico de un paciente?",
        "¿qué hago si un adulto se atraganta con un objeto?",
    ],
)
def test_full_new_questions_are_not_follow_ups(question):
    assert not is_follow_up(question)


def test_follow_up_with_a_back_reference_is_searched_with_the_previous_question():
    messages = [
        HumanMessage(content="¿qué hago si un adulto se atraganta?"),
        AIMessage(content="Cinco golpes en la espalda [1]."),
        HumanMessage(content="que cosa no puedo olvidar sobre eso?"),
    ]
    assert _search_query(messages) == (
        "¿qué hago si un adulto se atraganta? que cosa no puedo olvidar sobre eso?"
    )


def test_history_drops_old_citations_and_echoed_question_tags():
    messages = [
        HumanMessage(content="¿qué hago?"),
        AIMessage(content="<question>¿Qué pasos?</question> Cinco golpes [citation:145098]."),
        HumanMessage(content="¿y eso?"),
    ]
    assert [m.content for m in _history(messages)] == ["¿qué hago?", "Cinco golpes."]


def test_group_missing_from_the_excerpts_is_reported():
    assert missing_groups("y como seria en niños?", "adultos con obstrucción") == ["niños"]
    assert missing_groups("y en niños?", "en niños pequeños se recomienda") == []
    assert missing_groups("¿qué hago si se atraganta?", "adultos") == []
