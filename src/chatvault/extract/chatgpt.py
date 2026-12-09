"""Extract ChatGPT conversations from an export zip into episode JSONL.

Reads every ``conversations-*.json`` straight out of the export zip (nothing is
unpacked to disk) and writes one JSON object per conversation, in the same shape
as the Claude extractor so both feed the same chunkers. Structure is documented
in docs/notes/02-chatgpt-export.md.

Standard library only (see CLAUDE.md).

Usage:
    chatvault extract EXPORT_ZIP --out PATH
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

SOURCE = "chatgpt"
MEMBER_RE = re.compile(r"(?:^|/)conversations(?:-\d+)?\.json$")
KEPT_CONTENT_TYPES = {"text", "multimodal_text"}
KEPT_ROLES = {"user", "assistant"}
DEFAULT_OUT = Path("data/extracted/chatgpt.jsonl")
CAPTURED_PREFIX = "captured:"

# Web-search answers carry citation markers in private-use characters:
# U+E200 "cite" U+E202 "turn0search0" ... U+E201. Remove the whole span; then drop the
# loose delimiters (U+E200-E206, e.g. a citation cut off before its end) but keep the words
# between them.
CITATION_RE = re.compile("\ue200[^\ue201]*\ue201")
LOOSE_MARKERS_RE = re.compile("[\ue200-\ue206]")


def to_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat().replace("+00:00", "Z")


def stable_id(conv_id: str) -> str:
    return f"{SOURCE}:{conv_id}"


def clean(text: str) -> str:
    return LOOSE_MARKERS_RE.sub("", CITATION_RE.sub("", text)).strip()


def main_line(mapping: dict, current_node: str | None) -> list[dict]:
    """Messages on the branch the user ended on, oldest first.

    Edits and regenerations make the mapping a tree; ``current_node`` is the leaf
    that was on screen, so walking ``parent`` links up from it gives that version.
    """
    path, seen, node_id = [], set(), current_node
    while node_id and node_id in mapping and node_id not in seen:  # seen guards loops
        seen.add(node_id)
        node = mapping[node_id]
        if node.get("message"):
            path.append(node["message"])
        node_id = node.get("parent")
    path.reverse()
    return path


def message_text(content: dict, drops: Counter) -> str:
    """Typed text plus voice transcriptions; images and other parts are counted, not kept."""
    texts = []
    for part in content.get("parts") or []:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict) and part.get("content_type") == "audio_transcription":
            texts.append(part.get("text") or "")
            drops[f"{CAPTURED_PREFIX}voice_transcription"] += 1
        elif isinstance(part, dict):
            drops[f"part:{part.get('content_type')}"] += 1
    return clean("\n".join(t for t in texts if t))


def attachments(message: dict) -> list[dict]:
    """File names and types only: the export keeps file bodies as separate opaque blobs."""
    return [
        {"file_name": a.get("name") or "", "file_type": a.get("mime_type") or "", "text": ""}
        for a in (message.get("metadata") or {}).get("attachments") or []
    ]


def extract_conversation(conv: dict, drops: Counter) -> dict | None:
    on_path = main_line(conv.get("mapping") or {}, conv.get("current_node"))
    drops[f"{CAPTURED_PREFIX}off_branch_messages"] += sum(
        1 for n in (conv.get("mapping") or {}).values() if n.get("message")
    ) - len(on_path)

    messages = []
    for msg in on_path:
        role = (msg.get("author") or {}).get("role")
        ctype = (msg.get("content") or {}).get("content_type")
        if role not in KEPT_ROLES:
            drops[f"message:role:{role}"] += 1
            continue
        if ctype not in KEPT_CONTENT_TYPES:
            drops[f"message:type:{ctype}"] += 1
            continue
        text = message_text(msg["content"], drops)
        if not text:
            drops[f"message:empty:{role}"] += 1
            continue
        created = msg.get("create_time") or conv["create_time"]
        messages.append({
            "id": msg["id"],
            "role": role,
            "created_at": to_utc(created),
            "text": text,
            "attachments": attachments(msg),
            "documents": [],
        })

    if not messages:
        drops["conversation:no_kept_messages"] += 1
        return None

    return {
        "id": stable_id(conv.get("conversation_id") or conv["id"]),
        "source": SOURCE,
        "title": conv.get("title") or "",
        "summary": "",
        "created_at": to_utc(conv["create_time"]),
        "updated_at": to_utc(conv.get("update_time") or conv["create_time"]),
        "messages": messages,
    }


def iter_conversations(export_zip: Path) -> Iterator[dict]:
    with zipfile.ZipFile(export_zip) as z:
        members = sorted(n for n in z.namelist() if MEMBER_RE.search(n))
        if not members:
            raise FileNotFoundError(f"no conversations*.json in {export_zip}")
        for name in members:
            with z.open(name) as f:
                yield from json.load(f)


def run(export_zip: Path, out_path: Path) -> tuple[int, Counter]:
    """Extract every conversation and write JSONL atomically. Returns (written, counts)."""
    drops: Counter = Counter()
    episodes = [
        ep for conv in iter_conversations(export_zip) if (ep := extract_conversation(conv, drops))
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export_zip", type=Path, help="the ChatGPT data-export zip")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    written, drops = run(args.export_zip, args.out)
    print(f"wrote {written} conversations to {args.out}")
    for heading, captured in (("captured:", True), ("dropped:", False)):
        print(heading)
        for reason, n in sorted(drops.items()):
            if reason.startswith(CAPTURED_PREFIX) == captured:
                print(f"  {reason.removeprefix(CAPTURED_PREFIX):<36} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
