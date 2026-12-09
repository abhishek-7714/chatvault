"""Extract Claude.ai conversations from an export into episode JSONL.

Reads ``conversations.json`` straight out of every ``conversations-*.zip`` in an
export folder (nothing is unpacked to disk) and writes one JSON object per
conversation. Structure is documented in docs/notes/01-claude-export.md.

Standard library only (see CLAUDE.md).

Usage:
    chatvault extract EXPORT --out PATH
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path

SOURCE = "claude"
ROOT_PARENT = "00000000-0000-4000-8000-000000000000"
ZIP_GLOB = "conversations-*.zip"
ZIP_MEMBER = "conversations.json"
KEPT_BLOCK_TYPE = "text"
ROLE_MAP = {"human": "user", "assistant": "assistant"}
DEFAULT_OUT = Path("data/extracted/claude.jsonl")
CAPTURED_PREFIX = "captured:"

KIND_BY_EXTENSION = {
    **dict.fromkeys((".md", ".txt", ".tex", ".rst"), "prose"),
    **dict.fromkeys((".html", ".htm", ".svg", ".xml"), "markup"),
    **dict.fromkeys((".py", ".js", ".jsx", ".ts", ".tsx", ".sql", ".cypher", ".sh"), "code"),
    **dict.fromkeys((".json", ".yml", ".yaml", ".csv", ".toml"), "data"),
}

# Tool name -> function(input) returning (path, text). Register with @document_tool.
DocumentFn = Callable[[dict], tuple[str, str]]
DOCUMENT_TOOLS: dict[str, DocumentFn] = {}


def to_utc(value: str) -> str:
    """Normalise an ISO 8601 timestamp to UTC with a ``Z`` suffix.

    Naive timestamps are assumed to already be UTC (the export has none, but
    other sources might).
    """
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def stable_id(uuid: str) -> str:
    return f"{SOURCE}:{uuid}"


def main_line(messages: list[dict]) -> list[dict]:
    """Return the conversation's kept path, oldest first.

    Start at the newest message and follow ``parent_message_uuid`` back until
    reaching ROOT_PARENT or a parent that isn't in ``messages``. Messages not on
    that path are abandoned edits/regenerations (or an older root) and are dropped.
    """
    if not messages:
        return []

    by_uuid = {m["uuid"]: m for m in messages}
    current = max(messages, key=lambda m: to_utc(m["created_at"]))

    path: list[dict] = []
    seen: set[str] = set()
    while current["uuid"] not in seen:
        seen.add(current["uuid"])
        path.append(current)
        parent_id = current.get("parent_message_uuid")
        if parent_id == ROOT_PARENT or parent_id not in by_uuid:
            break
        current = by_uuid[parent_id]

    path.reverse()
    return path


def is_document_block(block: dict) -> bool:
    return block.get("type") == "tool_use" and block.get("name") in DOCUMENT_TOOLS


def kept_text(message: dict, drops: Counter) -> str:
    """Join the message's top-level text blocks; count every other block dropped.

    tool_use blocks from a registered document tool are not counted here;
    ``documents`` accounts for them.
    """
    parts = []
    for block in message.get("content") or []:
        kind = block.get("type")
        if kind == KEPT_BLOCK_TYPE:
            text = (block.get("text") or "").strip()
            if text:
                parts.append(text)
        elif not is_document_block(block):
            drops[f"block:{kind}"] += 1
    return "\n\n".join(parts)


def document_tool(*names: str) -> Callable[[DocumentFn], DocumentFn]:
    """Register a capture function for one or more tool names."""

    def decorator(fn: DocumentFn) -> DocumentFn:
        for name in names:
            DOCUMENT_TOOLS[name] = fn
        return fn

    return decorator


@document_tool("create_file")
def _create_file(inp: dict) -> tuple[str, str]:
    return inp.get("path") or "", inp.get("file_text") or ""


@document_tool("Write")
def _write(inp: dict) -> tuple[str, str]:
    return inp.get("file_path") or "", inp.get("content") or ""


def document_kind(path: str) -> str:
    return KIND_BY_EXTENSION.get(Path(path).suffix.lower(), "other")


def documents(message: dict, drops: Counter) -> list[dict]:
    """Files the assistant wrote via a registered tool, kept apart from the text."""
    out = []
    for block in message.get("content") or []:
        if not is_document_block(block):
            continue
        tool = block["name"]
        path, text = DOCUMENT_TOOLS[tool](block.get("input") or {})
        if not text.strip():
            drops[f"document:empty:{tool}"] += 1
            continue
        drops[f"{CAPTURED_PREFIX}document:{tool}"] += 1
        out.append(
            {
                "id": f"{stable_id(message['uuid'])}:doc:{len(out)}",
                "path": path,
                "kind": document_kind(path),
                "tool": tool,
                "text": text,
            }
        )
    return out


def attachments(message: dict) -> list[dict]:
    """Uploaded files with extracted text, kept apart from the message text."""
    out = []
    for att in message.get("attachments") or []:
        text = (att.get("extracted_content") or "").strip()
        if text:
            out.append(
                {
                    "file_name": att.get("file_name") or "",
                    "file_type": att.get("file_type") or "",
                    "text": text,
                }
            )
    return out


def older_versions(messages: list[dict]) -> set[str]:
    """Find files that were replaced later in the same chat.

    ``messages`` are the kept messages, oldest first. Each has a ``documents``
    list; each document has an ``id`` and a ``path``. If the same path appears
    more than once, every copy except the last one is an older version.
    Return the ids of those older versions. Documents with an empty path are
    never treated as the same file.
    """
    last_id: dict[str, str] = {}
    stale: set[str] = set()
    for message in messages:
        for document in message["documents"]:
            path = document["path"]
            if not path:
                continue
            previous = last_id.get(path)
            if previous is not None:
                stale.add(previous)
            last_id[path] = document["id"]
    return stale


def drop_older_versions(messages: list[dict], drops: Counter) -> list[dict]:
    """Remove older file versions, then remove messages left with nothing in them."""
    stale = older_versions(messages)
    if not stale:
        return messages
    drops["document:older_version"] += len(stale)
    out = []
    for m in messages:
        docs = [d for d in m["documents"] if d["id"] not in stale]
        if not m["text"] and not docs:
            drops["message:only_older_versions"] += 1
            continue
        out.append({**m, "documents": docs})
    return out


def extract_conversation(conv: dict, drops: Counter) -> dict | None:
    """Turn one raw conversation into an episode, or None if nothing is kept."""
    raw_messages = conv.get("chat_messages") or []
    if not raw_messages:
        drops["conversation:empty"] += 1
        return None

    path = main_line(raw_messages)
    drops["message:off_main_line"] += len(raw_messages) - len(path)

    messages = []
    for m in path:
        text = kept_text(m, drops)
        atts = attachments(m)
        docs = documents(m, drops)
        if not text and not docs:
            drops["message:no_text_with_attachments" if atts else "message:no_text"] += 1
            continue
        messages.append(
            {
                "id": stable_id(m["uuid"]),
                "role": ROLE_MAP.get(m.get("sender"), m.get("sender") or "unknown"),
                "created_at": to_utc(m["created_at"]),
                "text": text,
                "attachments": atts,
                "documents": docs,
            }
        )

    messages = drop_older_versions(messages, drops)
    if not messages:
        drops["conversation:no_kept_messages"] += 1
        return None

    return {
        "id": stable_id(conv["uuid"]),
        "source": SOURCE,
        "title": conv.get("name") or "",
        "summary": conv.get("summary") or "",
        "created_at": to_utc(conv["created_at"]),
        "updated_at": to_utc(conv["updated_at"]),
        "messages": messages,
    }


def iter_conversations(export: Path) -> Iterator[dict]:
    """Conversations from a Claude export in any of its shapes.

    - a folder of ``conversations-*.zip`` parts (newer exports, unpacked)
    - a zip holding those parts (newer exports, as downloaded)
    - a zip or folder holding ``conversations.json`` (older exports)
    """
    export = Path(export)
    if export.is_dir():
        parts = sorted(export.glob(ZIP_GLOB))
        if parts:
            for part in parts:
                with zipfile.ZipFile(part) as z, z.open(ZIP_MEMBER) as f:
                    yield from json.load(f)
            return
        plain = export / ZIP_MEMBER
        if plain.exists():
            yield from json.loads(plain.read_text(encoding="utf-8"))
            return
        raise FileNotFoundError(f"no {ZIP_GLOB} or {ZIP_MEMBER} in {export}")
    with zipfile.ZipFile(export) as outer:
        names = outer.namelist()
        parts = sorted(n for n in names if fnmatch(Path(n).name, ZIP_GLOB))
        if parts:
            for name in parts:
                with outer.open(name) as raw, zipfile.ZipFile(io.BytesIO(raw.read())) as z, \
                        z.open(ZIP_MEMBER) as f:
                    yield from json.load(f)
            return
        plain = [n for n in names if Path(n).name == ZIP_MEMBER]
        if not plain:
            raise FileNotFoundError(f"no {ZIP_GLOB} or {ZIP_MEMBER} in {export}")
        with outer.open(plain[0]) as f:
            yield from json.load(f)


def run(export_dir: Path, out_path: Path) -> tuple[int, Counter]:
    """Extract every conversation and write JSONL atomically.

    Returns (written, counts). Counts hold drop reasons plus ``captured:*`` tallies.
    """
    drops: Counter = Counter()
    episodes = [
        ep for conv in iter_conversations(export_dir) if (ep := extract_conversation(conv, drops))
    ]
    episodes.sort(key=lambda ep: (ep["created_at"], ep["id"]))

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for ep in episodes:
            f.write(json.dumps(ep, ensure_ascii=False) + "\n")
    os.replace(tmp, out_path)
    return len(episodes), drops


def latest_export_dir(data_dir: Path = Path("data")) -> Path:
    candidates = sorted(p for p in data_dir.glob("export-*") if p.is_dir())
    if not candidates:
        raise FileNotFoundError(f"no export-* folder in {data_dir}")
    return candidates[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export_dir", nargs="?", type=Path, help="default: newest data/export-*")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    export_dir = args.export_dir or latest_export_dir()
    written, drops = run(export_dir, args.out)
    print(f"wrote {written} conversations to {args.out}")
    for heading, captured in (("captured:", True), ("dropped:", False)):
        print(heading)
        for reason, n in sorted(drops.items()):
            if reason.startswith(CAPTURED_PREFIX) == captured:
                print(f"  {reason.removeprefix(CAPTURED_PREFIX):<36} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
