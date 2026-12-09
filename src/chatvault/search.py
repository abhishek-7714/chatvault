"""Find the past chat a question refers to.

question -> vector (Voyage, "query" mode) -> Atlas vector search over pieces
-> pieces grouped into chats -> optional rerank of the top chats by reading
their best pieces next to the question.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from chatvault.store import VECTOR_INDEX, to_binary

ScoreFn = Callable[[str, list[str]], list[float]]

# "Nothing found" cut-offs, measured on 300 real questions + 70 with no right answer
# (questions about things never discussed). Below the cut-off, search returns nothing
# instead of the closest-but-unrelated chats.
MIN_COSINE = 0.43  # vector search, "exchange" pieces: kept 93% real, turned away 96% (held out)
MIN_RERANK = 0.52  # rerank-2.5 relevance, top 10 chats x 3 pieces: kept 95% real, turned away 98% (held out)


def atlas_to_cosine(score: float) -> float:
    """Atlas reports cosine indexes as (1 + cosine) / 2; undo that."""
    return 2.0 * score - 1.0


@dataclass
class ChatHit:
    conversation_id: str
    title: str
    source: str
    started: datetime | None
    score: float
    pieces: list[str] = field(default_factory=list)


def vector_search(pieces, query_vector: Sequence[float], *, limit: int = 100,
                  source: str | None = None) -> list[dict]:
    """Closest pieces, best first. ``pieces`` is the Atlas collection."""
    stage = {
        "index": VECTOR_INDEX, "path": "embedding", "queryVector": to_binary(query_vector),
        "numCandidates": max(10 * limit, 200), "limit": limit,
    }
    if source:
        stage["filter"] = {"source": source}
    return list(pieces.aggregate([
        {"$vectorSearch": stage},
        {"$project": {"_id": 0, "conversation_id": 1, "title": 1, "source": 1, "text": 1,
                      "start_at": 1, "score": {"$meta": "vectorSearchScore"}}},
    ]))


def group_chats(hits: Sequence[dict]) -> list[ChatHit]:
    """One entry per chat, ranked by its best piece; pieces kept in match order."""
    chats: dict[str, ChatHit] = {}
    for h in hits:
        c = chats.get(h["conversation_id"])
        if c is None:
            c = chats[h["conversation_id"]] = ChatHit(
                h["conversation_id"], h.get("title") or "Untitled", h.get("source", ""),
                h.get("start_at"), atlas_to_cosine(h.get("score", 0.5)))
        c.pieces.append(h["text"])
    return list(chats.values())


def rerank(query: str, chats: list[ChatHit], score_fn: ScoreFn, *, top_chats: int = 10,
           pieces_per_chat: int = 3) -> list[ChatHit]:
    """Re-order the top chats by the reranker's score for their best few pieces.

    Tested on 80 questions: 10 chats x 3 pieces kept all the gain of 20 x 3 at half the
    cost, while 1 piece per chat lost it (one piece is too little evidence).
    """
    head, tail = chats[:top_chats], chats[top_chats:]
    pairs = [(c, text) for c in head for text in c.pieces[:pieces_per_chat]]
    scores = score_fn(query, [text for _, text in pairs])
    best: dict[str, float] = {}
    for (c, _), s in zip(pairs, scores, strict=True):
        best[c.conversation_id] = max(best.get(c.conversation_id, float("-inf")), s)
    for c in head:
        c.score = best[c.conversation_id]
    head.sort(key=lambda c: -c.score)  # stable: ties keep vector order
    return head + tail


def confident(chats: list[ChatHit], cutoff: float | None) -> list[ChatHit]:
    """All chats if the best one clears ``cutoff``, else none ("nothing found")."""
    if cutoff is None or (chats and chats[0].score >= cutoff):
        return chats
    return []


def search(question: str, pieces, embed_query: Callable[[list[str]], list[list[float]]],
           reranker: ScoreFn | None = None, *, limit: int = 10, source: str | None = None,
           top_chats: int = 10, pieces_per_chat: int = 3,
           cutoff: float | None | str = "auto") -> list[ChatHit]:
    """Best chats for ``question``; empty when nothing is a confident match.

    ``cutoff="auto"`` uses the measured default for the scoring in use (vector or
    reranker); ``None`` always returns the closest chats.
    """
    [qv] = embed_query([question])
    chats = group_chats(vector_search(pieces, qv, source=source))
    if reranker is not None:
        chats = rerank(question, chats, reranker, top_chats=top_chats,
                       pieces_per_chat=pieces_per_chat)
    if cutoff == "auto":
        cutoff = MIN_RERANK if reranker is not None else MIN_COSINE
    return confident(chats, cutoff)[:limit]
