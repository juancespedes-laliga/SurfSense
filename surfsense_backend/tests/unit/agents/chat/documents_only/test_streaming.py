"""Answers shown paragraph by paragraph, each checked before it is shown."""

from __future__ import annotations

import asyncio

import pytest

from app.agents.chat.documents_only import answer as answer_module
from app.agents.chat.documents_only.answer import _CheckedStream, split_ready

pytestmark = pytest.mark.unit

_CONTEXT = (
    "<retrieved_context>\n<document>\n"
    "  [1] Ante obstrucción grave de la vía aérea por cuerpo extraño confirme la "
    "seguridad de la escena y anime a la persona a toser.\n"
    "  [2] Signos de obstrucción grave: tos débil o ausente, imposibilidad para "
    "hablar, cianosis y alteración del estado mental.\n"
    "</document>\n</retrieved_context>"
)


def test_split_ready_keeps_the_paragraph_still_being_written():
    ready, rest = split_ready("Primer párrafo [1].\n\nSegundo a medio")
    assert ready == "Primer párrafo [1].\n\n"
    assert rest == "Segundo a medio"


def test_split_ready_keeps_a_lead_in_with_its_list():
    ready, rest = split_ready("Siga estos pasos:\n\n- Paso uno")
    assert ready == ""
    assert rest == "Siga estos pasos:\n\n- Paso uno"


def _run(stream: _CheckedStream, pieces: list[str], sent: list[str]) -> str:
    async def go() -> str:
        for piece in pieces:
            await stream.feed(piece)
        return await stream.finish()

    return asyncio.run(go())


@pytest.fixture
def sent(monkeypatch):
    shown: list[str] = []

    async def fake_stream(text: str) -> None:
        shown.append(text)

    monkeypatch.setattr(answer_module, "_stream_to_chat", fake_stream)
    return shown


def test_supported_paragraphs_are_shown_as_they_complete(sent):
    stream = _CheckedStream(_CONTEXT, lead="**Según tus documentos**\n\n")
    first = (
        "Confirme la seguridad de la escena y anime a la persona a toser [1].\n\n"
    )
    second = "Signos de obstrucción grave: tos débil, imposibilidad para hablar [2]."
    text = _run(stream, [first[:20], first[20:], second], sent)
    assert stream.started
    assert sent[0].startswith("**Según tus documentos**\n\nConfirme")
    assert sent[1].startswith("\n\nSignos")
    # What the chat received is the lead plus the returned text.
    assert "".join(sent) == stream.lead + text


def test_unsupported_answer_is_never_shown(sent):
    stream = _CheckedStream(_CONTEXT)
    text = _run(
        stream,
        ["Los astronautas entrenan natación orbital en piscinas gigantes.\n\n"],
        sent,
    )
    assert not stream.started
    assert text == ""
    assert sent == []
