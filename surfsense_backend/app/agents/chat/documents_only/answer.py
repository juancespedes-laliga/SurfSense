"""Graph node: one model call that answers from the retrieved excerpts."""

from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.agents.chat.multi_agent_chat.shared.citations import load_registry
from app.agents.chat.multi_agent_chat.shared.citations.markers import (
    to_frontend_payload,
)
from app.services.figures import strip_figures

from .figures import cited_numbers, figures_with_citations, tag_figure
from .grounding import ground_answer
from .models import load_small_llm, load_vision_llm
from .retrieve import is_follow_up, latest_question
from .routing import is_meta_question, latest_images
from .state import DocumentsOnlyState

logger = logging.getLogger(__name__)

_PROMPT = (Path(__file__).with_name("answer_prompt.md")).read_text(encoding="utf-8")
# Chat-model calls with this tag are not relayed to the chat stream.
_INTERNAL_TAG = "surfsense:internal"
_IMAGE_NOTE = (
    "The user attached images to their latest message. Read and describe them "
    "when the question is about them; those statements need no citation. Keep "
    "using the excerpts, with citations, for anything about the documents."
)
_NO_VISION_NOTE = (
    "The user attached images, but no vision model is set up, so you cannot see "
    "them. Say so in one sentence, then answer from the excerpts."
)
_SMALL_TALK_PROMPT = (
    "You are the assistant of the user's document workspace. The user sent a "
    "greeting, thanks or a short acknowledgement. Reply in one or two friendly "
    "sentences in the language of their message, and offer to answer questions "
    "about their documents. Do not make up any document content."
)
_META_PROMPT = (
    "You are the assistant of the user's document workspace (their institution's "
    "protocols, manuals, programs and formats). The user asks what you are or "
    "what you can do. Answer briefly, in the language of their message, from "
    "this list only:\n"
    "- Answer questions using only the content of their indexed documents, "
    "with a citation for each statement and the name of the source document.\n"
    "- Open each citation to see the exact excerpt it comes from.\n"
    "- Show the figures and diagrams of the documents (click to enlarge).\n"
    "- Say plainly when something is not in their documents instead of "
    "inventing it.\n"
    "- Search a specific document when they mention it with @.\n"
    "Give one or two example questions about patient safety, hand hygiene, "
    "biosafety or code blue protocols. Do not claim any other ability."
)
# Earlier turns give follow-ups like "where was it founded?" their subject.
# Only sent for follow-ups: with a full new question, old turns only pull a
# small local model back to the previous topic.
_HISTORY_MESSAGES = 4
_NO_CONTEXT = (
    "<retrieved_context>\nNo matching excerpts were found.\n</retrieved_context>"
)
# Earlier answers may hold an echoed question tag from an older prompt format.
_ECHOED_QUESTION = re.compile(r"<question>.*?</question>\s*", re.DOTALL | re.IGNORECASE)
# Citation markers in earlier answers point at excerpts the model cannot see
# this turn; left in, it copies them as if they backed a new statement.
_OLD_CITATION = re.compile(r"\s?\[(?:citation:[^\]\n]+|\d+(?:\s*[,;-]\s*\d+)*)\]")
# Closing "sources" line added to every documents answer, and the note on
# answers that do not come from the documents; both are for the reader only.
_SOURCES_LABEL = ("**Fuente:**", "**Fuentes:**")
_SOURCES_FOOTER = re.compile(r"\n*---\n\*\*Fuentes?:\*\*.*\Z", re.DOTALL)
NOT_FROM_DOCUMENTS_NOTE = "_(Esta respuesta no proviene de tus documentos.)_"


def _plain_text(content: Any) -> str:
    if isinstance(content, list):
        return " ".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
    return str(content or "").strip()


def _history(messages: list[Any]) -> list[Any]:
    """Prior user/assistant text only; tool traffic from the main agent is dropped."""
    prior: list[Any] = []
    for message in messages[:-1]:
        if isinstance(message, HumanMessage):
            text = latest_question([message])
        elif isinstance(message, AIMessage) and not message.tool_calls:
            # Attached figure links are for the user, not the model.
            text = strip_figures(_plain_text(message.content))
            text = _SOURCES_FOOTER.sub("", text).replace(NOT_FROM_DOCUMENTS_NOTE, "")
            text = _OLD_CITATION.sub("", _ECHOED_QUESTION.sub("", text)).strip()
        else:
            continue
        if text:
            prior.append(type(message)(content=text))
    return prior[-_HISTORY_MESSAGES:]


# Groups a question can narrow itself to. Asked about one the excerpts never
# mention, a small local model fills the gap from general knowledge (e.g.
# made-up choking steps for children); a note next to the question stops it.
_GROUPS: dict[str, tuple[str, ...]] = {
    "niños": ("niño", "niña", "infantil", "pediatr", "pediátr", "menor de edad", "menores"),
    "bebés o lactantes": ("bebé", "bebe", "lactante", "neonat", "recién nacido", "recien nacido"),
    "embarazadas": ("embaraz", "gestante", "gestación", "gestacion", "materna"),
    "adultos mayores": ("adulto mayor", "adultos mayores", "anciano", "geriátr", "geriatr"),
}


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def missing_groups(question: str, context: str) -> list[str]:
    """Groups the question asks about that no retrieved excerpt mentions."""
    asked, seen = _fold(question), _fold(context)
    return [
        group
        for group, stems in _GROUPS.items()
        if any(_fold(s) in asked for s in stems)
        and not any(_fold(s) in seen for s in stems)
    ]


def _group_note(groups: list[str]) -> str:
    names = ", ".join(groups)
    return (
        f"\n\n(Nota del sistema: los fragmentos recuperados no mencionan {names}. "
        f"Responde solo que los documentos no describen el caso de {names}; puedes "
        "decir, con cita, para qué caso sí lo describen. No des pasos, dosis ni "
        f"recomendaciones para {names}.)"
    )


def build_answer_node(llm: Any, workspace_id: int):
    async def answer(state: DocumentsOnlyState) -> dict[str, Any]:
        messages = state.get("messages", [])
        context = state.get("retrieved_context") or _NO_CONTEXT
        question = latest_question(messages)
        groups = missing_groups(question, context)
        user_text = question + (_group_note(groups) if groups else "")

        images = latest_images(messages)
        vision_llm = await load_vision_llm(workspace_id) if images else None
        if vision_llm is not None:
            model, note = vision_llm, f"\n\n{_IMAGE_NOTE}"
            content: Any = [{"type": "text", "text": user_text}, *images]
        else:
            model, content = llm, user_text
            note = f"\n\n{_NO_VISION_NOTE}" if images else ""

        # The excerpts go with the instructions and the user's turn is their
        # question alone: a local model that sees the question wrapped in tags
        # tends to echo the tags back into its answer.
        system = f"{_PROMPT}{note}\n\n{context}"
        history = _history(messages) if is_follow_up(question) else []
        prompt = [
            SystemMessage(content=system),
            *history,
            HumanMessage(content=content),
        ]
        retrieved = state.get("retrieved_context")
        # Drafted out of the user's sight (the stream skips internal-tagged
        # calls): every sentence is checked against the excerpts first, and
        # only what they back up is shown. Statements about attached images
        # cannot be checked against documents, so those answers pass as-is.
        reply = await model.ainvoke(
            prompt, config={"tags": [_INTERNAL_TAG, "documents-only-draft"]}
        )
        text = _plain_text(reply.content)
        if not images:
            text, dropped = ground_answer(text, retrieved)
            if dropped:
                logger.info("[documents_only] dropped %d unsupported sentence(s)", dropped)
        registry = load_registry(state)
        text += _figures_markdown(
            text, retrieved, state.get("figure_candidates"), registry
        )
        text += _sources_markdown(text, registry)
        await _stream_to_chat(text)
        reply.content = text
        return {"messages": [reply]}

    return answer


def _figures_markdown(
    text: str,
    context: str | None,
    candidates: list[str] | None = None,
    registry: Any = None,
) -> str:
    """Markdown for the figures of the excerpts the answer cites ("" if none).

    Done here rather than asked of the model: a local model often mangles long
    image links. Each figure is tagged with its citation's marker payload so
    the chat can show it under the paragraph that cites it.
    """
    if not text or not context:
        return ""
    figures = []
    for figure, n in figures_with_citations(text, context, candidates):
        entry = registry.resolve(n) if registry is not None else None
        payload = to_frontend_payload(entry) if entry else None
        figures.append(tag_figure(figure, str(payload)) if payload else figure)
    return "\n\n" + "\n\n".join(figures) if figures else ""


def _sources_markdown(text: str, registry: Any) -> str:
    """A closing line naming the documents the answer cites ("" if none).

    The citation chips show excerpt numbers; this tells the reader at a glance
    which documents the answer comes from.
    """
    if registry is None:
        return ""
    titles: list[str] = []
    for n in cited_numbers(text):
        entry = registry.resolve(n)
        title = (getattr(entry, "display", None) or {}).get("title") if entry else None
        if title and title not in titles:
            titles.append(title)
    if not titles:
        return ""
    if len(titles) == 1:
        return f"\n\n---\n{_SOURCES_LABEL[0]} {titles[0]}"
    return f"\n\n---\n{_SOURCES_LABEL[1]}\n" + "\n".join(f"- {t}" for t in titles)


async def _stream_to_chat(text: str) -> None:
    """Send the final answer to the chat through a fake chat model.

    The chat relays chat-model chunks only; the real call is internal-tagged
    so its unchecked draft never reaches the user.
    """
    if not text:
        return
    streamer = GenericFakeChatModel(messages=iter([AIMessage(content=text)]))
    await streamer.ainvoke([HumanMessage(content="answer")])


def build_small_talk_node(llm: Any, workspace_id: int):
    """Greetings and thanks: no search, and the small model when one is set."""

    async def small_talk(state: DocumentsOnlyState) -> dict[str, Any]:
        messages = state.get("messages", [])
        question = latest_question(messages)
        meta = is_meta_question(question)
        model = await load_small_llm(workspace_id) or llm
        prompt = [
            SystemMessage(content=_META_PROMPT if meta else _SMALL_TALK_PROMPT),
            *_history(messages),
            HumanMessage(content=question),
        ]
        if not meta:
            return {"messages": [await model.ainvoke(prompt)]}
        # Drafted internally, then sent with a note: this answer is about the
        # assistant, not taken from the user's documents.
        reply = await model.ainvoke(
            prompt, config={"tags": [_INTERNAL_TAG, "documents-only-meta"]}
        )
        text = f"{_plain_text(reply.content)}\n\n{NOT_FROM_DOCUMENTS_NOTE}"
        await _stream_to_chat(text)
        reply.content = text
        return {"messages": [reply]}

    return small_talk


__all__ = ["build_answer_node", "build_small_talk_node"]
