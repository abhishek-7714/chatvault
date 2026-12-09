"""Ingestor: extracted chats -> pieces -> Voyage vectors -> MongoDB Atlas.

Re-runnable: each chat's fingerprint (its piece texts + model + chunk method) is
saved, and chats whose fingerprint is unchanged are skipped. Work is done in
rounds of chats so a crash loses at most one round.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from chatvault import chunk
from chatvault.models import Conversation

DEFAULT_STRATEGY = "exchange"
CHATS_PER_ROUND = 50
TEXTS_PER_REQUEST = 128
TOKENS_PER_REQUEST = 100_000  # our chars/4 estimate; well under Voyage's per-request cap

EmbedFn = Callable[[list[str]], list[list[float]]]


def load_env(path: Path = Path(".env")) -> None:
    """Read KEY=VALUE lines into os.environ (existing variables win). No quotes magic."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def fingerprint(texts: Sequence[str], model: str, strategy: str) -> str:
    h = hashlib.sha256(f"{model}\0{strategy}".encode())
    for t in texts:
        h.update(b"\0" + t.encode())
    return h.hexdigest()


@dataclass
class Report:
    seen: int = 0
    skipped: int = 0
    written: int = 0
    pieces: int = 0
    est_tokens: int = 0
    changed_ids: list[str] = field(default_factory=list)


def chat_doc(conv: Conversation, fp: str, model: str, strategy: str, n_pieces: int) -> dict:
    return {
        "_id": conv.id, "source": conv.source, "title": conv.title,
        "created_at": conv.created_at, "updated_at": conv.updated_at,
        "message_count": len(conv.messages), "piece_count": n_pieces,
        "fingerprint": fp, "model": model, "strategy": strategy,
    }


def piece_doc(c: chunk.Chunk, conv: Conversation, vector, model: str, to_vector) -> dict:
    return {
        "_id": c.id, "conversation_id": conv.id, "source": conv.source, "title": conv.title,
        "strategy": c.strategy, "model": model, "text": c.text,
        "message_ids": list(c.message_ids), "start_at": c.start_at, "end_at": c.end_at,
        "token_estimate": c.token_estimate, "embedding": to_vector(vector),
    }


def token_batches(texts: Sequence[str], batch_size: int, max_tokens: int) -> list[list[str]]:
    """Consecutive groups under both limits; a single text over the token limit goes alone."""
    out: list[list[str]] = []
    group: list[str] = []
    used = 0
    for t in texts:
        cost = len(t) // 4 + 1
        if group and (len(group) >= batch_size or used + cost > max_tokens):
            out.append(group)
            group, used = [], 0
        group.append(t)
        used += cost
    if group:
        out.append(group)
    return out


def embed_all(texts: list[str], embed_fn: EmbedFn) -> list[list[float]]:
    vectors: list[list[float]] = []
    for batch in token_batches(texts, TEXTS_PER_REQUEST, TOKENS_PER_REQUEST):
        vectors.extend(embed_fn(batch))
    return vectors


def ingest(convs: Iterable[Conversation], store, embed_fn: EmbedFn | None, *, model: str,
           strategy: str = DEFAULT_STRATEGY, to_vector=lambda v: v,
           round_size: int = CHATS_PER_ROUND, log: Callable[[str], None] = lambda m: print(m, flush=True)) -> Report:
    """Index new or changed chats. ``embed_fn=None`` means dry run: count, send nothing."""
    split = chunk.get(strategy)
    report = Report()
    convs = list(convs)
    for start in range(0, len(convs), round_size):
        batch = convs[start:start + round_size]
        report.seen += len(batch)
        saved = store.fingerprints(c.id for c in batch)
        todo = []
        for conv in batch:
            pieces = split(conv)
            fp = fingerprint([p.text for p in pieces], model, strategy)
            if saved.get(conv.id) == fp:
                report.skipped += 1
                continue
            todo.append((conv, pieces, fp))
            report.pieces += len(pieces)
            report.est_tokens += sum(p.token_estimate for p in pieces)
            report.changed_ids.append(conv.id)
        if not todo or embed_fn is None:
            continue
        vectors = iter(embed_all([p.text for _, pieces, _ in todo for p in pieces], embed_fn))
        for conv, pieces, fp in todo:
            docs = [piece_doc(p, conv, next(vectors), model, to_vector) for p in pieces]
            store.replace_chat(chat_doc(conv, fp, model, strategy, len(pieces)), docs)
            report.written += 1
        log(f"  {report.seen}/{len(convs)} chats checked, {report.written} written, "
            f"{report.skipped} unchanged")
    return report
