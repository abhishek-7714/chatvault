# chatvault

**Your AI chats are a second brain you can't search. chatvault fixes that.**

You've had hundreds of conversations with ChatGPT and Claude: code you debugged, plans you
made, things you learned. Then you try to find one and get nothing, because you remember
*what it was about*, not what you typed.

chatvault takes your ChatGPT and Claude exports, puts them in a database you own, and lets you
search them the way you actually remember things:

```console
$ chatvault search "the kite that kept spinning, we fixed it with the tail thing"
 1. Stabilising a homemade diamond kite  [claude, 2025-03-14]  score 0.904
    My kite spins as soon as it lifts off. I've tried a shorter line and…
 2. ...

$ chatvault search "how to fold a fitted sheet"
Nothing in your chats looks like a confident match for that.
```

The second result matters as much as the first: **when you never talked about something,
chatvault says so** and doesn't hand you ten unrelated chats.

## Why chatvault

- **Both assistants, one place.** It reads the official ChatGPT and Claude export files as they
  come, including Claude's split `conversations-*.zip` exports.
- **Searches by meaning, not keywords.** "that bread that came out flat because of the cold
  kitchen" finds the chat even if none of those words are in it.
- **Knows when to say "nothing found".** A tested confidence cut-off stops it from sending
  unrelated chats to you, or to an AI that uses it as memory.
- **Runs in the cloud, on free tiers.** Your laptop does nothing but send text. A library of
  1,350 chats took about 9 minutes to ingest and fits easily in MongoDB Atlas's free cluster.
- **Re-runs are free.** Each chat gets a fingerprint, so only new or changed chats are sent again.
- **Measured, not guessed.** Every default below comes from a benchmark (see [Results](#results)).

## Use cases

**1. Find that thing you already figured out.** You solved a tricky bug, compared two job
offers, or worked out a recipe substitution months ago, in a chat you can't find. Describe it the
way you remember it: `chatvault search "the docker thing where the port was already taken"`.

**2. Give your AI assistant a long-term memory.** `chatvault search "..." --json` returns the
best-matching pieces of your past chats as JSON, or `[]` when there's nothing relevant. Feed that
into a prompt, an agent tool, or an MCP server, and your assistant can say "last time you decided
X" instead of starting from zero. Because chatvault says "nothing found" when nothing fits, it
won't stuff unrelated chats into your AI's context.

**3. One history across ChatGPT and Claude.** Switched assistants, or use both? Search both at
once (or one with `--source`), so moving to a new tool doesn't mean losing everything you
worked out in the old one.

**4. Look back at a project or a year.** Pull up everything you discussed about a project, a
course, or a job hunt, for a write-up, a performance review, a portfolio, or just to see how
your thinking changed. Searches like `"around exam season, the study schedule"` work because
chatvault matches meaning and rough dates, not exact words.

## Quickstart

You need [uv](https://docs.astral.sh/uv/) (one command to install: see its site) and a free
[MongoDB Atlas](https://www.mongodb.com/atlas) account. Setup takes about 10 minutes.

**1. Install chatvault** (works from any folder afterwards):

```bash
uv tool install git+https://github.com/abhishek-7714/chatvault
```

**2. Export your chats.**
- ChatGPT: Settings → Data controls → Export data. You'll get a `.zip` by email.
- Claude: Settings → Privacy → Export data. You'll get one zip, or several `conversations-*.zip` parts.

**3. Make a free database and key** in [MongoDB Atlas](https://cloud.mongodb.com):
- Create a free **M0** cluster.
- *Database Access*: add a user with `readWrite` on the `chatvault` database only.
- *Network Access*: add **your current IP** (not `0.0.0.0/0`).
- *Connect → Drivers*: copy the connection string.
- *AI Model APIs → Model API Keys*: create a key (it starts with `al-`).

**4. Run setup.** It asks for the connection string and key (hidden as you type), saves them to
`~/.config/chatvault/.env` (readable only by you), and tests both:

```bash
chatvault init
```

**5. Ingest and search:**

```bash
chatvault ingest ~/Downloads/chatgpt-export.zip ~/Downloads/claude-export/ --dry-run   # free preview
chatvault ingest ~/Downloads/chatgpt-export.zip ~/Downloads/claude-export/
chatvault search "that recipe i adapted for the air fryer"
```

Add new exports any time: re-running `ingest` only sends chats that are new or changed.

**Trouble?**
- *"SSL handshake failed" / timeouts:* your IP changed. Add the new one in Atlas → Network Access.
- *Search finds nothing right after the first ingest:* Atlas needs a minute to build the
  search index.

### Commands

| Command | What it does |
|---|---|
| `chatvault init` | One-time setup: saves your keys privately and tests them. |
| `chatvault extract EXPORT --out chats.jsonl` | Cleans an export into one JSON line per chat. Offline: nothing is sent anywhere. |
| `chatvault ingest EXPORT [EXPORT ...]` | Cuts chats into pieces, turns them into vectors, stores them in Atlas. Skips unchanged chats. |
| `chatvault ingest ... --dry-run` | Counts chats, pieces and tokens without calling any API. |
| `chatvault search "question"` | Finds the chats a question refers to, or says nothing matches. |
| `search --fast` | Skips the reranker (about 0.6 s quicker, a little less accurate). |
| `search --all` | Shows the closest chats even when none is a confident match. |
| `search --source claude` | Searches only Claude (or `chatgpt`) chats. |
| `search --json` | JSON output for scripts and AI tools (`[]` when nothing matches). |

## How it works

```
export.zip ─► extract ─► cut into pieces ─► Voyage embeddings ─► MongoDB Atlas
                         (one question +                         (vector index)
                          its answer)                                  │
question ─► Voyage embedding ─► vector search: top 100 pieces ◄────────┘
                                         │
                                group by chat ─► rerank top 10 chats × 3 pieces
                                         │
                       best score ≥ cut-off? ─► results   :   "nothing found"
```

- **Extract.** ChatGPT exports store each chat as a tree of edits. chatvault follows the branch
  you actually ended on, drops hidden reasoning, and strips citation markers. Claude exports are
  read as they come. Details: [docs/chatgpt-export.md](docs/chatgpt-export.md),
  [docs/claude-export.md](docs/claude-export.md).
- **Cut.** Each piece is one *exchange*: your message plus the reply. Very long exchanges are split.
- **Embed.** [Voyage AI](https://www.voyageai.com/) `voyage-4` (1024 dimensions). Documents and
  questions are embedded in their own modes.
- **Store.** One document per piece (text, vector, chat id, title, date, source) and one per
  chat (with its fingerprint). A chat is replaced as a whole, and its fingerprint is written
  last, so a crash never leaves it half-updated.
- **Search.** Atlas `$vectorSearch` finds the closest pieces, and they're grouped by chat.
  Voyage `rerank-2.5` then reads the question next to each top chat's three best pieces and
  re-orders them. If even the best chat scores below the cut-off, you get "nothing found".

## Results

The defaults were picked with a benchmark, not by taste.

**The test set.** 135 chats (40% Claude, 60% ChatGPT), with 370 questions written by Claude
Sonnet 5.5 in six "half-remembered" styles: rushed fragments, rambling, describing only how it
felt, rough dates, "what was that thing where…", and what was decided. 70 of the questions have
**no right answer**: 40 on unrelated topics, and 30 near-misses in areas the person often
discusses but about things they never asked.

**How to cut the chats** (11 methods tried on 300 answerable questions). "Search only" is
plain vector search. "+ reranker" is what chatvault does by default:

| Cut | Right chat 1st, search only | Right chat 1st, + reranker | In top 5, + reranker |
|---|---|---|---|
| Exchange with title header | 87% | **94%** | 98% |
| One exchange per piece *(default)* | 87% | 93% | 97% |
| Fixed 512 tokens | 90% | 93% | 98% |
| Messages split by 3-hour gaps | 88% | not tested | n/a |
| Whole chat as one piece | 84% | not tested | n/a |
| Only your messages | 73% | not tested | n/a |

The top four are a statistical tie. Compared question by question, they differ on only 2–3
questions out of 300. Two methods clearly lose: whole chats blur topics together, and your
messages alone throw away half the meaning. The default is "one exchange per piece" because it
turns away near-miss questions best (see below). On an earlier, more specific set of 70
questions, the title-header version led with 96%. Titles help most when the question shares
words with them.

**Saying "nothing found".** Each cut-off was tuned on half the questions and checked on the
other half, repeated over 200 random splits:

| Scoring | Cut-off | Real questions answered | No-answer questions turned away |
|---|---|---|---|
| Vector only, exchange pieces | cosine 0.43 | 93% | 96% |
| Vector only, fixed 512 tokens | cosine 0.44 | 94% | 87% |
| **Reranker, exchange pieces** *(default)* | **0.52** | **95%** | **98%** |

Exchange pieces turn away near-miss questions far better than fixed-size pieces (97% vs 83%),
which is why they're the default. A fixed-size window can half-match many topics at once.

On the full library (1,352 chats in Atlas, 10× the test set), a spot check of 10 questions put
the right chat first 9 times. The 10th was turned away rather than answered wrongly.

*Caveat:* the questions were written by a model from the chats themselves. Real people are
messier, so treat these as best-case numbers.

## Privacy

Your chats are personal. Here's exactly where the text goes:

- **Your MongoDB Atlas cluster.** You own it. Use a database user limited to the `chatvault`
  database, an IP access list with only your address, and (optionally) a separate read-only
  user for search (`MONGODB_SEARCH_URI`). In Atlas, also consider blocking MongoDB support
  access and turning off the generative-AI features in Data Explorer.
- **Voyage AI** (owned by MongoDB) receives the text to compute embeddings and rerank scores.
  If you create a key on dashboard.voyageai.com instead of in Atlas, check that account's
  setting for using your data to train models. Keys made in Atlas are billed and governed
  with your Atlas account.
- **Nothing else.** No telemetry. `extract` and `ingest --dry-run` send nothing at all.

Your keys live in `~/.config/chatvault/.env` with owner-only permissions (a `.env` in the
current folder takes priority if present). `.gitignore` blocks `.env`, exports, `*.jsonl` and `data/`, so your chats and keys stay out of git.

## Cost

On free tiers, a typical personal library costs nothing:

- **Atlas M0:** free, 512 MB. 1,350 chats used about 80 MB.
- **Voyage:** new accounts get a large free token allowance. Ingesting 1,350 chats used about
  6.8M tokens; each search uses a few hundred.

## Development

```bash
git clone https://github.com/abhishek-7714/chatvault && cd chatvault
uv sync
uv run pytest        # every test uses made-up chats; no network
uv run ruff check .
```

Contributions are welcome. Good first areas: more export formats (Gemini, Copilot), a local
embedding option, and a small web UI.

## License

MIT
