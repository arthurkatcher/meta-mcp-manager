"""BM25 tool search index."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from rank_bm25 import BM25Okapi

from meta_manager.catalog.store import CatalogStore, ToolRow

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


@dataclass
class SearchHit:
    tool_id: str
    server_id: str
    name: str
    description: str
    score: float


class ToolIndexer:
    def __init__(self) -> None:
        self._tools: list[ToolRow] = []
        self._corpus: list[list[str]] = []
        self._bm25: BM25Okapi | None = None
        self._lock = threading.RLock()

    def rebuild(self, tools: list[ToolRow]) -> None:
        # Build offline then swap under lock for atomic readers
        tools_list = list(tools)
        corpus = [
            tokenize(f"{t.server_id} {t.name} {t.description}") for t in tools_list
        ]
        bm25 = BM25Okapi(corpus) if corpus else None
        with self._lock:
            self._tools = tools_list
            self._corpus = corpus
            self._bm25 = bm25

    def rebuild_from_store(self, store: CatalogStore) -> None:
        self.rebuild(store.all_tools())

    def search(self, query: str, top_k: int = 10) -> list[SearchHit]:
        with self._lock:
            tools = list(self._tools)
            bm25 = self._bm25
        if not bm25 or not tools:
            return []
        tokens = tokenize(query)
        if not tokens:
            # empty query → return first top_k by id order
            return [
                SearchHit(
                    tool_id=t.id,
                    server_id=t.server_id,
                    name=t.name,
                    description=t.description,
                    score=0.0,
                )
                for t in tools[:top_k]
            ]
        scores = bm25.get_scores(tokens)
        ranked = sorted(
            enumerate(scores),
            key=lambda x: x[1],
            reverse=True,
        )
        hits: list[SearchHit] = []
        for idx, score in ranked[:top_k]:
            if score <= 0 and tokens:
                # still include low scores if nothing better; skip zero if we have positives
                if hits and hits[0].score > 0:
                    continue
            t = tools[idx]
            hits.append(
                SearchHit(
                    tool_id=t.id,
                    server_id=t.server_id,
                    name=t.name,
                    description=t.description,
                    score=float(score),
                )
            )
        # If all zero, fall back to substring match
        if hits and all(h.score == 0 for h in hits):
            q = query.lower()
            sub = [
                SearchHit(
                    tool_id=t.id,
                    server_id=t.server_id,
                    name=t.name,
                    description=t.description,
                    score=1.0,
                )
                for t in tools
                if q in t.name.lower()
                or q in t.description.lower()
                or q in t.server_id.lower()
            ]
            if sub:
                return sub[:top_k]
        return hits[:top_k]
