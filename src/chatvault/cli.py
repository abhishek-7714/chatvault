"""chatvault command line.

    chatvault init                                 # one-time setup: keys -> ~/.config/chatvault/.env
    chatvault extract EXPORT --out chats.jsonl     # offline clean-up, nothing is sent anywhere
    chatvault ingest EXPORT [EXPORT ...]           # pieces -> vectors -> MongoDB Atlas
    chatvault ingest EXPORT --dry-run              # count what would be sent; no API calls
    chatvault search "that chat about kite design" [--fast] [--all] [--source claude]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

from chatvault import sources
from chatvault.ingest import DEFAULT_STRATEGY, ingest, load_env


def config_path() -> Path:
    """Where ``chatvault init`` keeps settings (override with CHATVAULT_CONFIG)."""
    return Path(os.environ.get("CHATVAULT_CONFIG", Path.home() / ".config" / "chatvault" / ".env"))


def config_lines(mongodb_uri: str, voyage_key: str, db_name: str = "chatvault") -> list[str]:
    """Settings file contents. Atlas-made Voyage keys (al-...) use MongoDB's endpoint."""
    lines = ["# chatvault settings (keep private)", f"MONGODB_URI={mongodb_uri}",
             f"MONGODB_DB={db_name}", f"VOYAGE_API_KEY={voyage_key}"]
    if voyage_key.startswith("al-"):
        lines.append("VOYAGE_API_URL=https://ai.mongodb.com/v1")
    return lines


def write_private(path: Path, lines: list[str]) -> None:
    """Write a file only the current user can read (0600), creating folders as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def cmd_init(args) -> int:
    from getpass import getpass

    path = config_path()
    if path.exists() and not args.force:
        print(f"Settings already exist at {path}. Use --force to replace them.")
        return 1
    print("chatvault setup. Typing is hidden; nothing is printed or sent anywhere but a test call.\n"
          "1) MongoDB Atlas connection string (Atlas > Connect > Drivers),\n"
          "   e.g. mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/")
    uri = getpass("   MONGODB_URI: ").strip()
    print("2) Voyage key: Atlas > AI Model APIs > Model API Keys (al-...), or dashboard.voyageai.com (pa-...)")
    key = getpass("   VOYAGE_API_KEY: ").strip()
    if not uri.startswith("mongodb") or not key:
        print("That doesn't look right: the connection string starts with mongodb+srv://")
        return 2
    write_private(path, config_lines(uri, key))
    for k, v in (("MONGODB_URI", uri), ("VOYAGE_API_KEY", key)):
        os.environ[k] = v
    if key.startswith("al-"):
        os.environ["VOYAGE_API_URL"] = "https://ai.mongodb.com/v1"
    print(f"\nSaved to {path} (readable only by you). Testing…")
    ok = True
    try:
        from chatvault import store
        store.connect_db().client.admin.command("ping")
        print("   MongoDB Atlas: connected")
    except Exception as e:  # noqa: BLE001 - show any connection problem plainly
        ok = False
        print(f"   MongoDB Atlas: FAILED ({e.__class__.__name__}). Is your IP on the Atlas access list?")
    try:
        from chatvault import voyage
        voyage.VoyageEmbedder(input_type="query", retries=1)(["connection test"])
        print("   Voyage: working")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"   Voyage: FAILED ({e.__class__.__name__}). Check the key.")
    if ok:
        print("\nAll set. Next: chatvault ingest ~/Downloads/<your-export>.zip")
    return 0 if ok else 2


def cmd_extract(args) -> int:
    kind, n, counts = sources.extract_to_jsonl(args.export, args.out)
    print(f"{kind}: wrote {n} conversations to {args.out}")
    print_counts(counts)
    return 0


def cmd_ingest(args) -> int:
    from chatvault import store, voyage

    counts: Counter = Counter()
    convs = []
    for path in args.exports:
        found = list(sources.load(path, counts))
        print(f"{path}: {sources.detect(path)}, {len(found)} conversations")
        convs.extend(found)

    db = store.MongoStore(store.connect_db())
    embedder = None if args.dry_run else voyage.VoyageEmbedder(model=args.model)
    if embedder:
        db.ensure_indexes(embedder.dimensions)
    started = time.monotonic()
    r = ingest(convs, db, embedder, model=args.model, strategy=args.strategy,
               to_vector=store.to_binary)
    verb = "would send" if args.dry_run else "sent"
    print(f"\n{r.seen} chats: {r.skipped} unchanged, {len(r.changed_ids)} new/changed "
          f"({r.pieces} pieces, ~{r.est_tokens / 1e6:.2f}M tokens {verb}).")
    if embedder:
        print(f"Voyage counted {embedder.tokens_used:,} tokens in "
              f"{(time.monotonic() - started) / 60:.1f} min.")
    return 0


def cmd_search(args) -> int:
    from chatvault import store, voyage
    from chatvault.search import search

    db = store.connect_db(read_only=True)
    hits = search(
        args.question, db["pieces"], voyage.VoyageEmbedder(model=args.model, input_type="query"),
        None if args.fast else voyage.VoyageReranker(), limit=args.limit, source=args.source,
        cutoff=None if args.all else "auto",
    )
    if args.json:
        print(json.dumps([{"rank": i, "conversation_id": h.conversation_id, "title": h.title,
                           "source": h.source,
                           "date": h.started.date().isoformat() if h.started else None,
                           "score": round(h.score, 4), "pieces": h.pieces[:3]}
                          for i, h in enumerate(hits, 1)], ensure_ascii=False, indent=2))
        return 0
    if not hits:
        print("Nothing in your chats looks like a confident match for that.\n"
              "(Use --all to see the closest chats anyway.)")
        return 1
    for i, h in enumerate(hits, 1):
        date = f"{h.started:%Y-%m-%d}" if h.started else "????-??-??"
        snippet = " ".join(h.pieces[0].split())[: args.snippet]
        print(f"{i:>2}. {h.title}  [{h.source}, {date}]  score {h.score:.3f}")
        print(f"    {snippet}{'…' if len(snippet) == args.snippet else ''}")
    return 0


def print_counts(counts: Counter) -> None:
    for reason, n in sorted(counts.items()):
        print(f"  {reason:<40} {n}")


def build_parser() -> argparse.ArgumentParser:
    from chatvault.voyage import DEFAULT_MODEL

    p = argparse.ArgumentParser(prog="chatvault", description="Search your AI chat history.")
    sub = p.add_subparsers(dest="command", required=True)

    n = sub.add_parser("init", help="one-time setup: save your keys and test them")
    n.add_argument("--force", action="store_true", help="replace existing settings")
    n.set_defaults(fn=cmd_init)

    e = sub.add_parser("extract", help="export -> clean .jsonl (offline)")
    e.add_argument("export", type=Path)
    e.add_argument("--out", type=Path, required=True)
    e.set_defaults(fn=cmd_extract)

    i = sub.add_parser("ingest", help="index exports or .jsonl files into MongoDB Atlas")
    i.add_argument("exports", nargs="+", type=Path)
    i.add_argument("--dry-run", action="store_true", help="count only; send nothing")
    i.add_argument("--strategy", default=DEFAULT_STRATEGY, help="chunking method (default: exchange)")
    i.add_argument("--model", default=DEFAULT_MODEL)
    i.set_defaults(fn=cmd_ingest)

    s = sub.add_parser("search", help="find the chat a question refers to")
    s.add_argument("question")
    s.add_argument("--fast", action="store_true",
                   help="skip the reranker (about 0.6 s faster, a little less accurate)")
    s.add_argument("--source", choices=["claude", "chatgpt"])
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--all", action="store_true",
                   help="show the closest chats even when none is a confident match")
    s.add_argument("--snippet", type=int, default=160, help="characters of preview text")
    s.add_argument("--json", action="store_true",
                   help="machine-readable output ([] when nothing matches); for scripts and AI tools")
    s.add_argument("--model", default=DEFAULT_MODEL)
    s.set_defaults(fn=cmd_search)
    return p


def main(argv: list[str] | None = None) -> int:
    load_env()  # ./.env first (wins), then the settings `chatvault init` saved
    load_env(config_path())
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"chatvault: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
