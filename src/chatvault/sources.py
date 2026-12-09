"""Turn whatever the user points at into conversations.

Accepts a ChatGPT export zip, a Claude export (zip or unpacked folder), or a
``.jsonl`` file written by ``chatvault extract``. The format is detected from
the contents, not the file name, so renamed downloads still work.
"""

from __future__ import annotations

import json
import zipfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from chatvault.extract import chatgpt, claude
from chatvault.models import Conversation, load_conversations

SOURCES = ("chatgpt", "claude", "jsonl")


def detect(path: Path) -> str:
    path = Path(path)
    if path.suffix == ".jsonl":
        return "jsonl"
    if path.is_dir():
        if any(path.glob(claude.ZIP_GLOB)) or (path / claude.ZIP_MEMBER).exists():
            return "claude"
        raise ValueError(f"{path}: folder is not a Claude export")
    if not zipfile.is_zipfile(path):
        raise ValueError(f"{path}: expected a .zip export, a Claude export folder, or a .jsonl file")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    if any(chatgpt.MEMBER_RE.search(n) for n in names):
        # Both apps have used "conversations.json": peek at one record to tell them apart.
        first = _first_record(path, next(n for n in names if chatgpt.MEMBER_RE.search(n)))
        if first is None or "mapping" in first:
            return "chatgpt"
        if "chat_messages" in first:
            return "claude"
    if any(Path(n).name.startswith("conversations-") and n.endswith(".zip") for n in names):
        return "claude"
    raise ValueError(f"{path}: could not recognise this export (ChatGPT or Claude expected)")


def _first_record(zip_path: Path, member: str) -> dict | None:
    with zipfile.ZipFile(zip_path) as z, z.open(member) as f:
        data = json.load(f)
    return data[0] if data else None


def load(path: Path, counts: Counter | None = None) -> Iterator[Conversation]:
    """Conversations from one export or .jsonl file. Drop reasons are tallied in ``counts``."""
    counts = counts if counts is not None else Counter()
    kind = detect(path)
    if kind == "jsonl":
        yield from load_conversations(path)
        return
    reader = chatgpt if kind == "chatgpt" else claude
    for raw in reader.iter_conversations(path):
        if (ep := reader.extract_conversation(raw, counts)) is not None:
            yield Conversation.from_dict(ep)


def write_jsonl(convs: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for c in convs:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    tmp.replace(out)


def extract_to_jsonl(path: Path, out: Path) -> tuple[str, int, Counter]:
    """Offline step: export -> clean .jsonl, nothing leaves the machine."""
    counts: Counter = Counter()
    kind = detect(path)
    if kind == "jsonl":
        raise ValueError(f"{path} is already extracted")
    reader = chatgpt if kind == "chatgpt" else claude
    eps = [ep for raw in reader.iter_conversations(path)
           if (ep := reader.extract_conversation(raw, counts)) is not None]
    eps.sort(key=lambda ep: (ep["created_at"], ep["id"]))
    write_jsonl(eps, out)
    return kind, len(eps), counts
