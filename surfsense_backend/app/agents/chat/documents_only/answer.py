"""Graph node: one model call that answers from the retrieved excerpts."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import quote

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from sqlalchemy import select

from app.agents.chat.multi_agent_chat.shared.citations import load_registry
from app.agents.chat.multi_agent_chat.shared.citations.markers import (
    to_frontend_payload,
)
from app.db import Document, shielded_async_session
from app.services.carpetas_red import raiz_de_carpeta
from app.services.figures import strip_figures

from .figures import (
    RELATED_HEADING,
    RELATED_NOTE,
    REQUESTED_NOTE,
    cited_numbers,
    figures_with_citations,
    is_image_request,
    passages_by_citation,
    related_figures,
    requested_figures,
    tag_figure,
)
from .explain import DOCS_HEADING as EXPLAIN_DOCS_HEADING
from .explain import GENERAL_NOTE as EXPLAIN_GENERAL_NOTE
from .explain import GENERAL_PROMPT as EXPLAIN_GENERAL_PROMPT
from .explain import NOT_COVERED as EXPLAIN_NOT_COVERED
from .explain import compose as compose_explanation
from .explain import general_section, safe_general_text, split_sections
from .grounding import NOT_IN_DOCUMENTS, ground_answer, is_substantive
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
# Asked for an image the excerpts' text does not describe, but a related
# picture was found (see documents_only.figures.requested_figures).
IMAGES_ONLY_ANSWER = (
    "No encontré en el texto de tus documentos una descripción exacta de lo que "
    "pides, pero sí imágenes relacionadas."
)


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
            text = _SOURCES_FOOTER.sub("", text)
            for note in (NOT_FROM_DOCUMENTS_NOTE, EXPLAIN_GENERAL_NOTE):
                text = text.replace(note, "")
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


def build_answer_node(llm: Any, workspace_id: int, *, explain: bool = False):
    """``explain``: add a marked general explanation after the documents part
    (the "Explicar" mode the user picks in the chat; never decided per question)."""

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
        explaining = explain and not images
        system = f"{_PROMPT}{note}\n\n{context}"
        history = _history(messages) if is_follow_up(question) else []
        prompt = [
            SystemMessage(content=system),
            *history,
            HumanMessage(content=content),
        ]
        retrieved = state.get("retrieved_context")
        registry = load_registry(state)
        config = {"tags": [_INTERNAL_TAG, "documents-only-draft"]}
        # "Explicar": the general part is its own call that never sees the
        # excerpts (see explain.GENERAL_PROMPT). Started once the documents
        # call is streaming, so a one-at-a-time Ollama serves that one first.
        general_task: asyncio.Task[str] | None = None

        def start_general() -> None:
            nonlocal general_task
            if explaining and general_task is None:
                general_task = asyncio.create_task(
                    _general_explanation(llm, messages, question)
                )

        async def general_text() -> str:
            start_general()
            return await general_task if general_task is not None else ""

        candidates = state.get("figure_candidates")
        figure_docs = state.get("figure_docs")
        image_request = is_image_request(question)

        async def attachments(docs_text: str) -> str:
            """Figures of the cited excerpts, then the sources line.

            Asked for an image and none fits what the answer cites: the
            pictures of the document closest to the question, labelled as
            related, with that document as the source.
            """
            figures = _figures_markdown(
                docs_text,
                retrieved,
                candidates,
                registry,
                state.get("figure_ocr"),
                figure_docs,
            )
            sources = await _sources_markdown(docs_text, registry)
            if image_request and not figures:
                requested, document_id = requested_figures(candidates, figure_docs, [])
                if requested:
                    figures = (
                        f"\n\n{RELATED_HEADING}\n\n{REQUESTED_NOTE}\n\n"
                        + "\n\n".join(requested)
                    )
                    if not sources and document_id is not None:
                        sources = await _document_source_line(document_id)
            return figures + sources

        async def whole_answer(raw: str, *, check: bool) -> str:
            """The answer checked all at once, shown in one go."""
            text = clean_model_text(raw)
            covered = True
            if check:
                text, dropped = ground_answer(text, retrieved)
                if dropped:
                    logger.info(
                        "[documents_only] dropped %d unsupported sentence(s)", dropped
                    )
                covered = bool(text) and text not in (
                    NOT_IN_DOCUMENTS,
                    EXPLAIN_NOT_COVERED,
                )
                # Pictures carry no text the model can read, so it may say the
                # documents hold no image when one is there.
                if (
                    image_request
                    and not is_substantive(text)
                    and requested_figures(candidates, figure_docs, [])[0]
                ):
                    text, covered = IMAGES_ONLY_ANSWER, True
            if covered:
                text += await attachments(text)
            general = await general_text() if explaining else ""
            if explaining and (general or not covered):
                # Documents part first (checked, cited), then the general
                # explanation under its own heading, marked as not from documents.
                text = compose_explanation(text, general, covered)
            await _stream_to_chat(text)
            return text

        if images:
            # Statements about attached images cannot be checked against the
            # documents, so those answers pass as they are.
            reply = await model.ainvoke(prompt, config=config)
            reply.content = await whole_answer(_plain_text(reply.content), check=False)
            return {"messages": [reply]}

        # Drafted out of the user's sight (the stream skips internal-tagged
        # calls) and shown paragraph by paragraph as each one is checked
        # against the excerpts: only what they back up reaches the user.
        streamer = (
            _CheckedStream(retrieved, lead=f"{EXPLAIN_DOCS_HEADING}\n\n" if explaining else "")
            if retrieved and passages_by_citation(retrieved)
            else None
        )
        raw = ""
        final: Any = None
        async for chunk in model.astream(prompt, config=config):
            start_general()
            piece = _chunk_text(chunk.content)
            raw += piece
            final = chunk if final is None else final + chunk
            if streamer is not None and piece:
                await streamer.feed(piece)

        if streamer is not None:
            docs_text = await streamer.finish()
            if streamer.dropped:
                logger.info(
                    "[documents_only] dropped %d unsupported sentence(s)", streamer.dropped
                )
        if streamer is not None and streamer.started:
            tail = await attachments(docs_text)
            if explaining:
                tail += general_section(await general_text(), True)
            await _stream_to_chat(tail)
            text = streamer.lead + docs_text + tail
        else:
            # Nothing of substance was backed up (or no excerpts at all):
            # check the whole draft as one answer, as before streaming.
            text = await whole_answer(raw, check=True)

        reply = AIMessage(
            content=text,
            id=getattr(final, "id", None),
            response_metadata=getattr(final, "response_metadata", None) or {},
            usage_metadata=getattr(final, "usage_metadata", None),
        )
        return {"messages": [reply]}

    return answer


async def _general_explanation(llm: Any, messages: list[Any], question: str) -> str:
    """The marked general part of an "Explicar" answer ("" if it fails).

    Sees the recent conversation, so "explain the steps of the flow" is about
    the flow shown before, and never the excerpts.
    """
    prompt = [
        SystemMessage(content=EXPLAIN_GENERAL_PROMPT),
        *(_history(messages) if is_follow_up(question) else []),
        HumanMessage(content=question),
    ]
    try:
        reply = await llm.ainvoke(
            prompt, config={"tags": [_INTERNAL_TAG, "documents-only-general"]}
        )
    except Exception:
        logger.exception("[documents_only] general explanation failed")
        return ""
    # A stray section marker still splits off anything before it.
    _, general = split_sections(_plain_text(reply.content))
    return safe_general_text(general or _plain_text(reply.content))


# Math delimiters: a model sometimes wraps a copied footnote ("*Para las
# pacientes…") in $…$, and the chat then renders it as a formula, one letter
# per line.
_MATH = re.compile(r"\$\$?(?P<body>[^$\n]+?)\$\$?|\\\((?P<inline>[^\n]+?)\\\)")
_LATEX_TEXT = re.compile(r"\\(?:text|mathrm|textbf|textit)\{([^{}]*)\}")
_LATEX_COMMAND = re.compile(r"\\[a-zA-Z]+\s?|[{}^_]")


def _unmath(match: re.Match[str]) -> str:
    body = match.group("body") or match.group("inline") or ""
    body = _LATEX_TEXT.sub(r"\1", body)
    return _LATEX_COMMAND.sub("", body).replace("\\ ", " ").strip()


def clean_model_text(text: str) -> str:
    """Drop figure links the model copied (the answer adds its own figures
    under the paragraphs that cite them) and math markup around plain text."""
    text = strip_figures(text)
    text = _MATH.sub(_unmath, text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _figures_markdown(
    text: str,
    context: str | None,
    candidates: list[str] | None = None,
    registry: Any = None,
    ocr: dict[str, str] | None = None,
    figure_docs: dict[str, int] | None = None,
) -> str:
    """Markdown for the figures of the excerpts the answer cites ("" if none),
    then, under their own label, related figures from the cited documents.

    Done here rather than asked of the model: a local model often mangles long
    image links. Each figure is tagged with its citation's marker payload so
    the chat can show it under the paragraph that cites it.
    """
    if not text or not context:
        return ""
    figures = []
    matched = []
    for figure, n in figures_with_citations(text, context, candidates, ocr):
        matched.append(figure)
        entry = registry.resolve(n) if registry is not None else None
        payload = to_frontend_payload(entry) if entry else None
        figures.append(tag_figure(figure, str(payload)) if payload else figure)
    out = "\n\n" + "\n\n".join(figures) if figures else ""

    cited_documents: set[int] = set()
    if registry is not None:
        for n in cited_numbers(text):
            entry = registry.resolve(n)
            doc_id = (getattr(entry, "locator", None) or {}).get("document_id")
            if isinstance(doc_id, int):
                cited_documents.add(doc_id)
    related = related_figures(candidates, matched, text, figure_docs, cited_documents)
    if related:
        # Heading and note on one line, figures in one paragraph: the chat
        # shows them as a single gallery under a compact label.
        out += f"\n\n{RELATED_HEADING} · {RELATED_NOTE}\n\n" + "\n".join(related)
    return out


def _source_root() -> str | None:
    """The shared folder as users know it (``\\\\server\\share\\…``), if set.

    ``DOCUMENTS_SOURCE_ROOT`` wins; otherwise ``SYNC_CARPETA`` when it is a
    Windows path (the sync container sees the same folder under /mnt).
    """
    root = os.getenv("DOCUMENTS_SOURCE_ROOT") or os.getenv("SYNC_CARPETA") or ""
    root = root.strip().rstrip("\\/")
    return root if "\\" in root else None


def full_source_path(title: str, metadata: dict[str, Any] | None) -> str:
    """Where a synced file lives: shared folder + its path inside it.

    Falls back to "<folder>\\<path>" without a configured root, and to the
    title for documents that did not come from a synced folder.
    """
    metadata = metadata or {}
    file_path = metadata.get("file_path")
    if not isinstance(file_path, str) or not file_path:
        return title
    inner = file_path.strip("/\\").replace("/", "\\")
    folder = str(metadata.get("folder_name") or "").strip("/\\")
    # Folders added by address know their own root ("\\server\share\...\folder").
    shared_root = raiz_de_carpeta(folder) if folder else None
    if shared_root:
        return f"{shared_root}\\{inner}"
    root = _source_root()
    if root:
        # The root already ends in the synced folder ("…\2. SEGURIDAD DEL PACIENTE").
        if folder and not root.endswith(folder):
            root = f"{root}\\{folder}"
        return f"{root}\\{inner}"
    return f"{folder}\\{inner}" if folder else inner


async def _document_paths(document_ids: list[int]) -> dict[int, str]:
    """Full paths of the given documents ({} when the lookup fails)."""
    if not document_ids:
        return {}
    try:
        async with shielded_async_session() as session:
            rows = await session.execute(
                select(Document.id, Document.title, Document.document_metadata).where(
                    Document.id.in_(document_ids)
                )
            )
            return {
                doc_id: full_source_path(title, metadata)
                for doc_id, title, metadata in rows.all()
            }
    except Exception:
        logger.exception("[documents_only] could not read source paths")
        return {}


async def _document_source_line(document_id: int) -> str:
    """The sources line for one document, by id ("" if it cannot be read)."""
    try:
        async with shielded_async_session() as session:
            row = (
                await session.execute(
                    select(Document.title, Document.document_metadata).where(
                        Document.id == document_id
                    )
                )
            ).first()
    except Exception:
        logger.exception("[documents_only] could not read document %s", document_id)
        return ""
    if row is None or not row.title:
        return ""
    link = _source_link(row.title, full_source_path(row.title, row.document_metadata))
    return f"\n\n---\n{_SOURCES_LABEL[0]} {link}"


_SOURCE_HREF_PREFIX = "#fuente:"


def _source_link(title: str, path: str | None) -> str:
    """``[title](#fuente:<encoded path>)``, or the bare title with no path.

    A ``#`` link survives the chat's URL sanitizing (a custom scheme would
    not); the chat renders it as a button, never navigates to it.
    """
    label = title.replace("[", "\\[").replace("]", "\\]")
    if not path or path == title:
        return label
    return f"[{label}]({_SOURCE_HREF_PREFIX}{quote(path, safe='')})"


async def _sources_markdown(text: str, registry: Any) -> str:
    """A closing line naming the cited documents ("" if none).

    The citation chips show excerpt numbers; this tells the reader at a glance
    which files the answer comes from. Each name links to ``#fuente:<path>``;
    the chat turns those links into a button that opens a modal with the
    file's full path in the shared folder.
    """
    if registry is None:
        return ""
    cited: list[tuple[str, int | None]] = []
    for n in cited_numbers(text):
        entry = registry.resolve(n)
        if not entry:
            continue
        title = (getattr(entry, "display", None) or {}).get("title")
        doc_id = (getattr(entry, "locator", None) or {}).get("document_id")
        if title and all(title != t for t, _ in cited):
            cited.append((title, doc_id))
    if not cited:
        return ""
    paths = await _document_paths([d for _, d in cited if isinstance(d, int)])
    sources = [_source_link(title, paths.get(doc_id)) for title, doc_id in cited]
    if len(sources) == 1:
        return f"\n\n---\n{_SOURCES_LABEL[0]} {sources[0]}"
    return f"\n\n---\n{_SOURCES_LABEL[1]}\n" + "\n".join(f"- {s}" for s in sources)


async def _stream_to_chat(text: str) -> None:
    """Send the final answer to the chat through a fake chat model.

    The chat relays chat-model chunks only; the real call is internal-tagged
    so its unchecked draft never reaches the user.
    """
    if not text:
        return
    streamer = GenericFakeChatModel(messages=iter([AIMessage(content=text)]))
    await streamer.ainvoke([HumanMessage(content="answer")])


def _chunk_text(content: Any) -> str:
    """Text of one streamed chunk, spaces kept (unlike ``_plain_text``)."""
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return str(content or "")


# Paragraph break: where a streamed answer can be checked and shown.
_BLOCK_BREAK = re.compile(r"\n[ \t]*\n")


def split_ready(text: str) -> tuple[str, str]:
    """``(complete paragraphs, rest still being written)``.

    A paragraph ending in ":" ("Siga estos pasos:") waits for the one after
    it: checked alone, a lead-in whose list is still unwritten is dropped.
    """
    cut = start = 0
    for match in _BLOCK_BREAK.finditer(text):
        if not text[start : match.start()].rstrip().endswith(":"):
            cut = match.end()
        start = match.end()
    return text[:cut], text[cut:]


class _CheckedStream:
    """Shows a streamed answer paragraph by paragraph, each checked first.

    Nothing is shown until the checked text says something of substance, so
    an answer that turns out not to be in the documents is never half shown;
    when that never happens, ``started`` stays False and the caller checks
    the whole draft as one answer. ``lead`` goes before the first paragraph.
    """

    def __init__(self, context: str, lead: str = "") -> None:
        self._context = context
        self.lead = lead
        self._pending = ""
        self._held: list[str] = []
        self._shown: list[str] = []
        self.dropped = 0

    @property
    def started(self) -> bool:
        return bool(self._shown)

    async def feed(self, text: str) -> None:
        self._pending += text
        ready, self._pending = split_ready(self._pending)
        if ready.strip():
            await self._check(ready)

    async def finish(self) -> str:
        """Check what is left; return the text shown, without ``lead``."""
        rest, self._pending = self._pending, ""
        if rest.strip():
            await self._check(rest)
        return "\n\n".join(self._shown)

    async def _check(self, raw: str) -> None:
        piece, dropped = ground_answer(
            clean_model_text(raw), self._context, whole_answer=False
        )
        self.dropped += dropped
        if not piece:
            return
        if self.started:
            await _stream_to_chat(f"\n\n{piece}")
            self._shown.append(piece)
            return
        self._held.append(piece)
        held = "\n\n".join(self._held)
        if is_substantive(held):
            await _stream_to_chat(self.lead + held)
            self._shown.append(held)
            self._held = []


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
