"""Embed search queries with the model's query prefix.

Kept apart from ``document_converters`` (which imports ``app.db``) so the
retrievers can import it without an import cycle.
"""

from __future__ import annotations

import numpy as np

from app.config import config


def embed_query(text: str) -> np.ndarray:
    """Embed a search query (with the model's query prefix, e.g. e5's ``query: ``).

    Stored texts go through ``embed_text``/``embed_texts`` with the passage
    prefix; the two sides must match the model's training or search degrades.
    No embedding lock, as before: a chat search must not wait behind indexing.
    """
    return config.embedding_model_instance.embed(
        config.EMBEDDING_QUERY_PREFIX + text
    )


__all__ = ["embed_query"]
