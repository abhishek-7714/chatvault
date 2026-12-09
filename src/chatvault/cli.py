"""chatvault command line.

    chatvault extract EXPORT --out chats.jsonl     # offline clean-up, nothing is sent anywhere
    chatvault ingest EXPORT [EXPORT ...]           # pieces -> vectors -> MongoDB Atlas
    chatvault ingest EXPORT --dry-run              # count what would be sent; no API calls
    chatvault search "that chat about kite design" [--fast] [--all] [--source claude]
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

from chatvault import sources
from chatvault.ingest import DEFAULT_STRATEGY, ingest, load_env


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
    s.add_argument("--model", default=DEFAULT_MODEL)
    s.set_defaults(fn=cmd_search)
    return p


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"chatvault: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
