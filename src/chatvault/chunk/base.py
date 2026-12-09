"""Chunk type, strategy registry, and shared helpers.

A strategy is a function ``fn(conv, **params) -> Iterable[Piece]`` that only
decides how to group/split messages. The ``Strategy`` wrapper turns pieces into
``Chunk``s so ids, timestamps and token estimates are computed in one place.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any

from chatvault.models import Conversation, Message

CHARS_PER_TOKEN = 4
ROLE_LABELS = {"user": "User", "assistant": "Assistant"}
SEPARATOR = "\n\n"


def estimate_tokens(text: str) -> int:
    """Rough token count: characters / 4, rounded up."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def render_message(m: Message) -> str:
    return f"{ROLE_LABELS.get(m.role, m.role.title())}: {m.text}"


def render(messages: Iterable[Message]) -> str:
    return SEPARATOR.join(render_message(m) for m in messages)


@dataclass(frozen=True)
class Chunk:
    id: str
    conversation_id: str
    strategy: str
    text: str
    message_ids: tuple[str, ...]
    start_at: datetime
    end_at: datetime
    token_estimate: int


@dataclass(frozen=True)
class Piece:
    """What a strategy yields: chunk text plus the messages it came from."""

    text: str
    messages: tuple[Message, ...]


PieceFn = Callable[..., Iterable[Piece]]


@dataclass(frozen=True)
class Strategy:
    name: str
    fn: PieceFn
    params: Mapping[str, Any] = field(default_factory=dict)

    def __call__(self, conv: Conversation) -> list[Chunk]:
        # Strategies chunk message text only; messages that just carry documents
        # (no text) are hidden from them here, in one place.
        conv = replace(conv, messages=tuple(m for m in conv.messages if m.text.strip()))
        chunks: list[Chunk] = []
        for piece in self.fn(conv, **self.params):
            if not piece.text.strip() or not piece.messages:
                continue
            chunks.append(
                Chunk(
                    id=f"{self.name}:{conv.id}:{len(chunks)}",
                    conversation_id=conv.id,
                    strategy=self.name,
                    text=piece.text,
                    message_ids=tuple(m.id for m in piece.messages),
                    start_at=min(m.created_at for m in piece.messages),
                    end_at=max(m.created_at for m in piece.messages),
                    token_estimate=estimate_tokens(piece.text),
                )
            )
        return chunks


REGISTRY: dict[str, Strategy] = {}


def register(name: str, fn: PieceFn, **params: Any) -> Strategy:
    """Register ``fn`` under ``name`` with fixed ``params``. Names must be unique."""
    if name in REGISTRY:
        raise ValueError(f"strategy {name!r} is already registered")
    strategy = Strategy(name, fn, MappingProxyType(dict(params)))
    REGISTRY[name] = strategy
    return strategy


def get(name: str) -> Strategy:
    return REGISTRY[name]
