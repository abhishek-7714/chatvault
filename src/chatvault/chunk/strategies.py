"""Chunking strategies. To add one: write a function yielding Pieces, then register it.

Every function takes a Conversation plus keyword parameters and yields
``Piece(text, messages)``. Registration lines at the bottom bind parameters.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import timedelta

from chatvault.chunk.base import (
    CHARS_PER_TOKEN,
    SEPARATOR,
    Piece,
    register,
    render,
    render_message,
)
from chatvault.models import Conversation, Message

# --- helpers ----------------------------------------------------------------


def exchanges(messages: tuple[Message, ...]) -> list[tuple[Message, ...]]:
    """Group messages into exchanges.

    A new exchange starts at a user message that follows a non-user message, so
    consecutive user messages stay together and a leading assistant message
    forms its own exchange.
    """
    groups: list[list[Message]] = []
    for m in messages:
        starts_new = not groups or (m.role == "user" and groups[-1][-1].role != "user")
        if starts_new:
            groups.append([m])
        else:
            groups[-1].append(m)
    return [tuple(g) for g in groups]


def pack(messages: list[Message], max_tokens: int) -> Iterator[tuple[Message, ...]]:
    """Greedily pack whole messages into groups of at most ``max_tokens``.

    A single message larger than the cap becomes its own group (never cut).
    """
    group: list[Message] = []
    chars = 0
    for m in messages:
        add = len(render_message(m)) + (len(SEPARATOR) if group else 0)
        if group and math.ceil((chars + add) / CHARS_PER_TOKEN) > max_tokens:
            yield tuple(group)
            group, chars, add = [], 0, len(render_message(m))
        group.append(m)
        chars += add
    if group:
        yield tuple(group)


# --- strategies -------------------------------------------------------------


def fixed_window(conv: Conversation, *, tokens: int, overlap: float) -> Iterator[Piece]:
    """Character windows over the rendered conversation, ``overlap`` fraction shared."""
    spans = []
    pos = 0
    for i, m in enumerate(conv.messages):
        if i:
            pos += len(SEPARATOR)
        rendered = render_message(m)
        spans.append((pos, pos + len(rendered), m))
        pos += len(rendered)
    text = render(conv.messages)

    size = tokens * CHARS_PER_TOKEN
    step = size - int(size * overlap)
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        msgs = tuple(m for a, b, m in spans if a < end and b > start)
        yield Piece(text[start:end], msgs)
        if end == len(text):
            break
        start += step


def per_message(conv: Conversation) -> Iterator[Piece]:
    for m in conv.messages:
        yield Piece(render_message(m), (m,))


def per_exchange(conv: Conversation) -> Iterator[Piece]:
    for ex in exchanges(conv.messages):
        yield Piece(render(ex), ex)


def exchange_with_header(conv: Conversation) -> Iterator[Piece]:
    title = conv.title.strip() or "Untitled"
    for ex in exchanges(conv.messages):
        header = f"Conversation: {title}\nDate: {ex[0].created_at:%Y-%m-%d}"
        yield Piece(header + SEPARATOR + render(ex), ex)


def exchange_window(conv: Conversation, *, size: int, step: int) -> Iterator[Piece]:
    """``size`` exchanges per chunk, advancing ``step``; stops once the end is covered."""
    exs = exchanges(conv.messages)
    for start in range(0, len(exs), step):
        window = exs[start : start + size]
        msgs = tuple(m for ex in window for m in ex)
        yield Piece(render(msgs), msgs)
        if start + size >= len(exs):
            break


def time_gap_episodes(conv: Conversation, *, gap_hours: float, max_tokens: int) -> Iterator[Piece]:
    """Split where consecutive messages are > ``gap_hours`` apart, then pack to the cap."""
    gap = timedelta(hours=gap_hours)
    episodes: list[list[Message]] = []
    for m in conv.messages:
        if episodes and m.created_at - episodes[-1][-1].created_at <= gap:
            episodes[-1].append(m)
        else:
            episodes.append([m])
    for episode in episodes:
        for group in pack(episode, max_tokens):
            yield Piece(render(group), group)


def user_exchange(conv: Conversation) -> Iterator[Piece]:
    """Only the user's side of each exchange."""
    for ex in exchanges(conv.messages):
        users = tuple(m for m in ex if m.role == "user")
        if users:
            yield Piece(render(users), users)


def whole_conversation(conv: Conversation) -> Iterator[Piece]:
    yield Piece(render(conv.messages), conv.messages)


# --- registry ---------------------------------------------------------------

for _tokens in (128, 256, 512, 1024):
    register(f"fixed-{_tokens}", fixed_window, tokens=_tokens, overlap=0.15)
register("message", per_message)
register("exchange", per_exchange)
register("exchange-header", exchange_with_header)
register("exchange-window-3x2", exchange_window, size=3, step=2)
register("time-gap-3h", time_gap_episodes, gap_hours=3, max_tokens=1024)
register("user-exchange", user_exchange)
register("conversation", whole_conversation)
