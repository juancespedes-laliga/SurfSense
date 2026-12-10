"""Section cross-ref follow-up: detect labels, enrich query, merge hits."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import HumanMessage

from app.agents.chat.documents_only import follow_section_refs, retrieve
from app.agents.chat.multi_agent_chat.shared.retrieval.models import (
    ChunkHit,
    DocumentHit,
)

pytestmark = pytest.mark.unit


def _chunk(
    chunk_id: int, content: str, *, position: int | None = None, score: float = 1.0
) -> ChunkHit:
    return ChunkHit(
        chunk_id=chunk_id,
        content=content,
        position=position if position is not None else chunk_id,
        score=score,
    )


def _doc(
    document_id: int, *chunks: ChunkHit, title: str = "manual", score: float = 1.0
) -> DocumentHit:
    return DocumentHit(
        document_id=document_id,
        title=title,
        document_type="FILE",
        metadata={},
        score=score,
        chunks=list(chunks),
    )


def test_section_ref_labels_extract_es_and_en():
    text = (
        "Ver apartado 9 del protocolo. También la Sección 12 y section 3. "
        "Seccion 9 otra vez."
    )
    assert follow_section_refs.section_ref_labels(text) == (
        "apartado 9",
        "apartado 12",
        "apartado 3",
    )


def test_section_ref_labels_empty_without_refs():
    assert follow_section_refs.section_ref_labels("sin referencias numeradas") == ()


def test_documents_needing_follow_up_lists_docs_with_refs():
    hits = [
        _doc(1, _chunk(10, "ver apartado 9"), _chunk(11, "section 2")),
        _doc(2, _chunk(20, "nada")),
    ]
    assert follow_section_refs.documents_needing_follow_up(hits) == (1,)


def test_follow_up_query_none_without_refs():
    hits = [_doc(1, _chunk(1, "solo prosa"))]
    assert follow_section_refs.follow_up_query("vacunas", hits) is None


def test_follow_up_query_appends_apartado_labels():
    hits = [_doc(1, _chunk(1, "Protocolo: ver apartado 9 y sección 10"))]
    assert (
        follow_section_refs.follow_up_query("vacunas requeridas", hits)
        == "vacunas requeridas apartado 9 apartado 10"
    )


def test_merge_dedupes_chunks_and_keeps_higher_score():
    primary = [
        _doc(
            1,
            _chunk(1, "puntero apartado 9", score=0.9),
            title="bioseguridad",
            score=0.9,
        )
    ]
    secondary = [
        _doc(
            1,
            _chunk(1, "puntero apartado 9", score=0.2),
            _chunk(50, "| vacuna | dosis |", score=0.8),
            title="bioseguridad",
            score=0.8,
        ),
        _doc(2, _chunk(99, "otro", score=0.5), title="otro", score=0.5),
    ]
    merged = follow_section_refs.merge_document_hits(primary, secondary)
    assert [hit.document_id for hit in merged] == [1, 2]
    doc1 = merged[0]
    assert doc1.score == 0.9
    assert doc1.title == "bioseguridad"
    by_id = {chunk.chunk_id: chunk for chunk in doc1.chunks}
    assert by_id[1].score == 0.9
    assert by_id[50].content.startswith("| vacuna")


def _retrieve_runtime():
    runtime = MagicMock()
    runtime.context = MagicMock(
        mentioned_document_ids=None, mentioned_folder_ids=None
    )
    return runtime


def _session_cm():
    session = MagicMock()
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=None)
    return session_cm


@pytest.mark.asyncio
async def test_retrieve_skips_follow_up_when_hits_have_no_section_refs():
    hits = [_doc(1, _chunk(1, "sin apartado"))]
    search = AsyncMock(return_value=hits)
    tails = AsyncMock(side_effect=lambda _session, h: h)

    with (
        patch.object(retrieve, "shielded_async_session", return_value=_session_cm()),
        patch.object(retrieve, "referenced_document_ids", AsyncMock(return_value=[])),
        patch.object(retrieve, "search_chunks", search),
        patch.object(retrieve, "with_section_tails", tails),
        patch.object(retrieve, "with_section_context", AsyncMock(side_effect=lambda _session, h: h)),
        patch.object(retrieve, "build_context", return_value="<retrieved_context/>"),
        patch.object(retrieve, "RerankerService") as reranker_cls,
    ):
        reranker_cls.get_reranker_instance.return_value = None
        node = retrieve.build_retrieve_node(workspace_id=7)
        result = await node(
            {"messages": [HumanMessage(content="qué vacunas?")]},
            _retrieve_runtime(),
        )

    assert search.await_count == 1
    assert result["retrieved_context"] == "<retrieved_context/>"


@pytest.mark.asyncio
async def test_retrieve_runs_one_scoped_follow_up_when_hits_cite_a_section():
    first = [_doc(1, _chunk(1, "Ver apartado 9 del protocolo", score=0.9))]
    second = [_doc(1, _chunk(50, "| Hepatitis B | esquema |", score=0.7))]
    search = AsyncMock(side_effect=[first, second])
    tails = AsyncMock(side_effect=lambda _session, h: h)

    with (
        patch.object(retrieve, "shielded_async_session", return_value=_session_cm()),
        patch.object(retrieve, "referenced_document_ids", AsyncMock(return_value=[])),
        patch.object(retrieve, "search_chunks", search),
        patch.object(retrieve, "with_section_tails", tails),
        patch.object(retrieve, "with_section_context", AsyncMock(side_effect=lambda _session, h: h)),
        patch.object(retrieve, "build_context", return_value="<retrieved_context/>"),
        patch.object(retrieve, "RerankerService") as reranker_cls,
    ):
        reranker_cls.get_reranker_instance.return_value = None
        node = retrieve.build_retrieve_node(workspace_id=7)
        await node(
            {"messages": [HumanMessage(content="vacunas del protocolo")]},
            _retrieve_runtime(),
        )

    assert search.await_count == 2
    follow_call = search.await_args_list[1]
    assert follow_call.kwargs["query"] == "vacunas del protocolo apartado 9"
    assert follow_call.kwargs["scope"].document_ids == (1,)
    assert tails.await_count == 2
