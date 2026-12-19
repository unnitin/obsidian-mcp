"""Search pipeline — embed the query, rank by meaning and by keywords, merge the
two rankings, optionally rerank, and report each passage's similarity."""

from __future__ import annotations

import numpy as np

from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.models import Chunk, SearchResult, SourceType
from obsidian_search.store.vector_store import VectorStore

#: Reciprocal rank fusion constant: a passage scores 1 / (RRF_K + rank) in each
#: list it appears in. 60 is the usual value; it keeps one list's top hit from
#: drowning out passages both lists agree on.
RRF_K = 60


def fuse(*rankings: list[str]) -> list[str]:
    """Merge ranked lists of ids by reciprocal rank fusion, best first."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, 1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(scores, key=lambda i: scores[i], reverse=True)


class Searcher:
    def __init__(
        self,
        settings: Settings,
        store: VectorStore,
        embedder: Embedder,
        reranker: object | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.embedder = embedder
        self._reranker = reranker

    def search(
        self,
        query: str,
        top_k: int | None = None,
        source_types: list[str] | None = None,
        tags: list[str] | None = None,
    ) -> list[SearchResult]:
        if top_k is None:
            top_k = self.settings.default_top_k

        # Embed query
        query_vec: np.ndarray = self.embedder.encode_query(query)

        # ANN search — fetch more candidates than needed for post-filtering / reranking
        width = self.settings.rerank_candidates
        candidates = self.store.search(
            query_vector=query_vec, top_k=width, source_types=source_types, tags=tags
        )
        keyword_hits = (
            self.store.keyword_search(query, top_k=width, source_types=source_types, tags=tags)
            if self.settings.keyword_search
            else []
        )
        if not candidates and not keyword_hits:
            return []

        # Convert ANN L2 distances → cosine similarity scores in [0, 1].
        # sqlite-vec returns L2 distance on normalised vectors; cosine sim = 1 - dist²/2
        chunks: dict[str, Chunk] = {c.id: c for c, _ in [*candidates, *keyword_hits]}
        similarity: dict[str, float] = {
            chunk.id: float(np.clip(1.0 - (dist**2) / 2.0, 0.0, 1.0)) for chunk, dist in candidates
        }
        # Passages only the keywords found still report how close they are in
        # meaning, so every score means the same thing.
        missing = [i for i in chunks if i not in similarity]
        for chunk_id, vec in self.store.embeddings_for(missing).items():
            similarity[chunk_id] = float(np.clip(np.dot(query_vec, vec), 0.0, 1.0))

        order = fuse([c.id for c, _ in candidates], [c.id for c, _ in keyword_hits])
        ann_scored: list[tuple[Chunk, float]] = [
            (chunks[i], similarity.get(i, 0.0)) for i in order[:width]
        ]

        # Optional cross-encoder reranking.
        # The reranker returns raw logits (unbounded). We apply sigmoid so the
        # final scores are in (0, 1) and remain comparable with the ANN scores.
        if self._reranker is not None:
            from obsidian_search.search.reranker import Reranker

            if isinstance(self._reranker, Reranker):
                logit_candidates = self._reranker.rerank(query, ann_scored)
                ann_scored = [
                    (chunk, float(1.0 / (1.0 + np.exp(-logit))))
                    for chunk, logit in logit_candidates
                ]

        results: list[SearchResult] = []
        for chunk, score in ann_scored[:top_k]:
            results.append(
                SearchResult(
                    chunk_id=chunk.id,
                    content=chunk.content,
                    score=score,
                    source_type=SourceType(chunk.source_type),
                    file_path=chunk.file_path,
                    header_path=chunk.header_path,
                    url=chunk.url,
                )
            )

        return results
