"""Graph node: search the knowledge base once for the user's latest question."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import re
import unicodedata
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.agents.chat.multi_agent_chat.shared.citations import load_registry
from app.agents.chat.multi_agent_chat.shared.retrieval import SearchScope, build_context
from app.agents.chat.multi_agent_chat.shared.retrieval.hybrid_search import (
    search_chunks,
)
from app.agents.chat.runtime.references import referenced_document_ids
from app.agents.chat.shared.context import SurfSenseContextSchema
from app.db import Chunk, Document, shielded_async_session
from app.services.figures import FIGURE_MARKDOWN_RE, FIGURES_URL_PREFIX
from app.services.reranker_service import RerankerService
from app.utils.query_embedding import embed_query

from .figures import ocr_texts
from .follow_section_refs import (
    documents_needing_follow_up,
    follow_up_query,
    merge_document_hits,
)
from .section_context import with_section_context
from .section_tail import with_section_tails
from .state import DocumentsOnlyState

logger = logging.getLogger(__name__)

# Matches the main agent's search_knowledge_base default; enough for a
# focused answer while keeping the prompt small for local models.
_TOP_K = 5

_USER_QUERY = re.compile(r"<user_query>(.*?)</user_query>", re.DOTALL)
# Mention chips arrive rewritten to `/documents/...` paths; they scope the
# search but are noise inside the query text.
_MENTION_PATH = re.compile(r"`/[^`]*`")
_SPEAKER_PREFIX = re.compile(r"^\*\*\[[^\]]*\]:\*\*\s*")


def latest_question(messages: list[Any]) -> str:
    questions = _questions(messages, limit=1)
    return questions[0] if questions else ""


# A question this short is likely a follow-up ("¿y en pediatría?") that leans
# on the previous one for its subject. Longer ones name their own subject, and
# adding the previous question would pull the search back to the old topic.
_FOLLOW_UP_MAX_WORDS = 5
_WORDS = re.compile(r"\w+")
# Words that point back at the previous turn ("¿qué no puedo olvidar sobre
# eso?"): the question has no subject of its own whatever its length.
_BACK_REFERENCES = re.compile(
    r"\b(eso|esto|esa|ese|esas|esos|aquello|ahi|ahí|alli|allí|anterior|"
    r"lo mismo|en ese caso|en este caso|tambien|también|entonces|dicho|"
    r"lo que dijiste|lo que dices|mencionaste|explicame mas|explícame más|"
    r"mas detalle|más detalle)\b",
    re.IGNORECASE,
)
# "¿y en niños?", "¿y si no responde?", "¿pero qué pasa...?"
_FOLLOW_UP_START = re.compile(r"^\W*(y|pero|o sea|entonces|ademas|además)\b", re.IGNORECASE)
# Words that ask for more without naming a topic: "explícame un poco más
# detallado sobre los pasos" has none of its own. Stems match as prefixes of
# folded words, so typos like "exsplicame" and inflections still match.
_REQUEST_STEMS = (
    "explic", "exsplic", "esplic", "detall", "ampli", "profundi", "ejempl",
    "sencill", "resum", "inform", "entiend", "comprend", "signific", "aclar",
)
_FILLER_WORDS = frozenset(
    "paso pasos poco mejor simple claro clara cuenta cuentame dime dame dice "
    "decir puedes puede puedo podrias podria quiero quisiera favor porfa "
    "porfavor sobre como cual cuales este esta esto estos estas para pero "
    "porque donde cuando tiene tienen debo debe deben hacer hago haga seria "
    "entonces tambien ademas otra otro otros otras mucho mucha bien algo todo "
    "toda todos punto puntos parte partes tema aspecto aspectos quiere vez "
    "nuevo nueva nuevamente mismo misma "
    # What an answer showed ("el flujo de la imagen anterior"): they point
    # back at it rather than name a topic.
    "flujo flujos flujograma algoritmo diagrama figura imagen grafico tabla "
    "cuadro esquema proceso procedimiento secuencia etapas orden respuesta "
    "anterior previa previo arriba mostraste mostrado mostro dijiste "
    "explicaste mencionaste enviaste".split()
)
_MIN_TOPIC_WORD = 4
_FOLLOW_UP_CHAIN = 3
_REPEATED_LETTER = re.compile(r"(.)\1+")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def _squeeze(word: str) -> str:
    """Typos often double a letter ("expplicame"): compare without repeats."""
    return _REPEATED_LETTER.sub(r"\1", word)


_SQUEEZED_FILLER = frozenset(_squeeze(w) for w in _FILLER_WORDS)
_SQUEEZED_STEMS = tuple(_squeeze(s) for s in _REQUEST_STEMS)


def _topic_words(question: str) -> int:
    """Words that name a topic, i.e. not request words ("más", "pasos"...)."""
    count = 0
    for word in _WORDS.findall(_fold(question)):
        word = _squeeze(word)
        if (
            len(word) >= _MIN_TOPIC_WORD
            and word not in _SQUEEZED_FILLER
            and not word.startswith(_SQUEEZED_STEMS)
        ):
            count += 1
    return count


def is_follow_up(question: str) -> bool:
    """True when the question leans on the previous turn for its subject.

    A short question counts only if it names at most one topic word: "¿En qué
    parte?" leans on the previous turn, "¿Qué es el protocolo de Londres?"
    does not.
    """
    if not question:
        return False
    topics = _topic_words(question)
    return (
        (len(_WORDS.findall(question)) <= _FOLLOW_UP_MAX_WORDS and topics <= 1)
        or bool(_BACK_REFERENCES.search(question))
        or bool(_FOLLOW_UP_START.search(question))
        or topics == 0
    )


def _search_query(messages: list[Any]) -> str:
    """Latest question, plus the earlier ones it leans on.

    A follow-up like "where was it founded?" or "what must I not forget about
    that?" names no subject; the earlier questions supply it, going back past
    other follow-ups ("¿y los pasos?" → "¿y eso qué tiene que ver?") to the
    last question that named a topic. A full new question is searched on its
    own, so the excerpts match what was asked now instead of the earlier topic.
    """
    questions = _questions(messages, limit=_FOLLOW_UP_CHAIN + 1)
    if not questions:
        return ""
    used = [questions[0]]
    for earlier in questions[1:]:
        if not is_follow_up(used[-1]):
            break
        used.append(earlier)
    return " ".join(reversed(used))


def _questions(messages: list[Any], *, limit: int) -> list[str]:
    found: list[str] = []
    for message in reversed(messages):
        if isinstance(message, HumanMessage) and (
            text := _question_text(message.content)
        ):
            found.append(text)
            if len(found) == limit:
                break
    return found


def _question_text(content: Any) -> str:
    if isinstance(content, list):
        content = " ".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    text = str(content or "")
    if match := _USER_QUERY.search(text):
        text = match.group(1)
    text = _SPEAKER_PREFIX.sub("", text)
    return _MENTION_PATH.sub(" ", text).strip()


def build_retrieve_node(workspace_id: int):
    reranker = RerankerService.get_reranker_instance()

    async def retrieve(
        state: DocumentsOnlyState, runtime: Runtime[SurfSenseContextSchema]
    ) -> dict[str, Any]:
        query = _search_query(state.get("messages", []))
        if not query:
            return {"retrieved_context": None}

        context = runtime.context
        registry = load_registry(state)
        async with shielded_async_session() as session:
            pinned = await referenced_document_ids(
                session,
                workspace_id=workspace_id,
                document_ids=getattr(context, "mentioned_document_ids", None),
                folder_ids=getattr(context, "mentioned_folder_ids", None),
            )
            hits = await search_chunks(
                session,
                workspace_id=workspace_id,
                query=query,
                scope=SearchScope(document_ids=pinned or None),
                top_k=_TOP_K,
            )
            hits = await with_section_tails(session, hits)
            # Cross-refs ("ver apartado 9") are far from the section body;
            # one scoped follow-up per turn pulls that body into context.
            follow_docs = documents_needing_follow_up(hits)
            follow_query = follow_up_query(query, hits)
            if follow_docs and follow_query:
                follow_hits = await search_chunks(
                    session,
                    workspace_id=workspace_id,
                    query=follow_query,
                    scope=SearchScope(document_ids=follow_docs),
                    top_k=_TOP_K,
                )
                hits = await with_section_tails(
                    session, merge_document_hits(hits, follow_hits)
                )
            # Last, once every chunk is in: label each with its section and
            # bring the sibling subsections (one team per service).
            hits = await with_section_context(session, hits)
            figure_candidates, figure_ocr, figure_docs = await _figure_candidates(
                session, workspace_id=workspace_id, query=query, pinned=pinned
            )
        rendered = await asyncio.to_thread(
            _render_within_budget, query, hits, registry, reranker
        )
        return {
            "retrieved_context": rendered,
            "citation_registry": registry,
            "figure_candidates": figure_candidates,
            "figure_ocr": figure_ocr,
            "figure_docs": figure_docs,
        }

    return retrieve


# The excerpts travel with the instructions, which the model call refuses to
# trim, so they must fit the model's input budget with room for the prompt,
# history and question. ~12k characters is ~3.5k tokens of Spanish text.
_MAX_CONTEXT_CHARS = int(os.getenv("DOCUMENTS_ONLY_MAX_CONTEXT_CHARS", "12000"))


def _render_within_budget(
    query: str, hits: list[Any], registry: Any, reranker: Any
) -> str | None:
    """Render the excerpts, dropping the weakest ones until they fit the budget.

    Hits arrive best first; the last hit goes first, then the last chunks of
    the one left. Dropped passages may stay registered; unused numbers are
    harmless.
    """
    rendered = build_context(query, hits, registry, reranker=reranker)
    while (
        rendered
        and len(rendered) > _MAX_CONTEXT_CHARS
        and (len(hits) > 1 or len(hits[0].chunks) > 1)
    ):
        if len(hits) > 1:
            hits = hits[:-1]
        else:
            hits = [dataclasses.replace(hits[0], chunks=hits[0].chunks[:-1])]
        rendered = build_context(query, hits, registry, reranker=reranker)
    return rendered


# Figure chunks nearest to the question; the answer keeps only those whose
# caption matches what it cites, so a loose neighbour is harmless.
_FIGURE_CANDIDATES = 10
# A chunk holding only pictures (e.g. the hand-washing steps of a PDF) has no
# text to match; it is ranked by the closest of its neighbours instead.
_FIGURE_NEIGHBOURS = 2


async def _figure_candidates(
    session: Any, *, workspace_id: int, query: str, pinned: Any
) -> tuple[list[str], dict[str, str], dict[str, list[int]]]:
    """Figure links from the chunks closest to the question that hold a figure,
    the OCR text found right before each (for generic "Figura" captions), and
    where each one is: ``[document_id, chunk position, index in the chunk]``
    (for the "related images" of an answer, shown in document order).

    A figure usually sits in a chunk of its own (caption + image) that the
    text search ranks low, even when the cited text is about it. Each figure
    chunk is ranked by the closest chunk within ``_FIGURE_NEIGHBOURS``
    positions of it in its document, itself included.
    """
    try:
        query_embedding = await asyncio.to_thread(embed_query, query)
        # Filter first, rank after: figure chunks are few, and letting the
        # HNSW index rank first would keep only the few figure chunks among
        # its ~40 nearest of the whole table. MATERIALIZED stops the planner
        # from pushing the ORDER BY back into the index.
        figure_chunks = (
            select(Chunk.content, Chunk.document_id, Chunk.position)
            .join(Document, Document.id == Chunk.document_id)
            .where(
                Document.workspace_id == workspace_id,
                Chunk.content.like(f"%{FIGURES_URL_PREFIX}%"),
            )
        )
        if pinned:
            figure_chunks = figure_chunks.where(Document.id.in_(list(pinned)))
        cte = figure_chunks.cte("figure_chunks").prefix_with("MATERIALIZED")
        near = aliased(Chunk)
        distance = (
            select(func.min(near.embedding.op("<=>")(query_embedding)))
            .where(
                near.document_id == cte.c.document_id,
                near.position.between(
                    cte.c.position - _FIGURE_NEIGHBOURS,
                    cte.c.position + _FIGURE_NEIGHBOURS,
                ),
            )
            .scalar_subquery()
        )
        stmt = (
            select(cte.c.content, cte.c.document_id, cte.c.position)
            .order_by(distance)
            .limit(_FIGURE_CANDIDATES)
        )
        rows = (await session.execute(stmt)).all()
    except Exception:
        # Figures are an extra; never break the search.
        logger.exception("[documents_only] figure candidates failed")
        return [], {}, {}
    figures: list[str] = []
    ocr: dict[str, str] = {}
    places: dict[str, list[int]] = {}
    for content, document_id, position in rows:
        for index, figure in enumerate(FIGURE_MARKDOWN_RE.findall(content)):
            if figure not in figures:
                figures.append(figure)
                places[figure] = [document_id, position, index]
        for figure, text in ocr_texts(content).items():
            ocr.setdefault(figure, text)
    return figures, ocr, places


__all__ = ["build_retrieve_node", "is_follow_up", "latest_question"]
