"""Shared data model for extracted conversations (the extractor's JSONL output)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


def parse_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Attachment:
    file_name: str
    file_type: str
    text: str


@dataclass(frozen=True)
class Document:
    """A file the assistant generated (e.g. via create_file / Write)."""

    id: str
    path: str
    kind: str
    tool: str
    text: str


@dataclass(frozen=True)
class Message:
    id: str
    role: str
    created_at: datetime
    text: str
    attachments: tuple[Attachment, ...] = ()
    documents: tuple[Document, ...] = ()

    @classmethod
    def from_dict(cls, d: dict) -> Message:
        return cls(
            id=d["id"],
            role=d["role"],
            created_at=parse_time(d["created_at"]),
            text=d["text"],
            attachments=tuple(Attachment(**a) for a in d.get("attachments") or ()),
            documents=tuple(Document(**x) for x in d.get("documents") or ()),
        )


@dataclass(frozen=True)
class Conversation:
    id: str
    source: str
    title: str
    summary: str
    created_at: datetime
    updated_at: datetime
    messages: tuple[Message, ...]

    @classmethod
    def from_dict(cls, d: dict) -> Conversation:
        return cls(
            id=d["id"],
            source=d.get("source", ""),
            title=d.get("title") or "",
            summary=d.get("summary") or "",
            created_at=parse_time(d["created_at"]),
            updated_at=parse_time(d["updated_at"]),
            messages=tuple(Message.from_dict(m) for m in d["messages"]),
        )


def load_conversations(path: Path) -> Iterator[Conversation]:
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield Conversation.from_dict(json.loads(line))
