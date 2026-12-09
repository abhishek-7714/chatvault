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

## Quickstart

You need Python 3.11+, [uv](https://docs.astral.sh/uv/), and a free
[MongoDB Atlas](https://www.mongodb.com/atlas) account.

```bash
git clone https://github.com/abhishek-7714/chatvault && cd chatvault
uv sync
cp .env.example .env        # then fill in the two keys (steps 2 and 3 below)
```

1. **Export your chats.**
   - ChatGPT: Settings → Data controls → Export data. You'll get a `.zip` by email.
   - Claude: Settings → Privacy → Export data. You'll get one zip, or several
     `conversations-*.zip` parts.
2. **Create a database.** In Atlas, create a free M0 cluster and a database user with
   `readWrite` on the `chatvault` database only. Add *your* IP to the access list (not
   `0.0.0.0/0`). Put the connection string in `MONGODB_URI`.
3. **Get an embedding key.** In Atlas: AI Model APIs → Model API Keys → create one. Put it in
   `VOYAGE_API_KEY`.
4. **Check what would be sent (no API calls yet):**
   ```bash
   uv run chatvault ingest ~/Downloads/chatgpt-export.zip ~/Downloads/claude-export/ --dry-run
   ```
5. **Ingest and search:**
   ```bash
   uv run chatvault ingest ~/Downloads/chatgpt-export.zip ~/Downloads/claude-export/
   uv run chatvault search "that recipe i adapted for the air fryer"
   ```

### Commands

| Command | What it does |
|---|---|
| `chatvault extract EXPORT --out chats.jsonl` | Cleans an export into one JSON line per chat. Offline: nothing is sent anywhere. |
| `chatvault ingest EXPORT [EXPORT ...]` | Cuts chats into pieces, turns them into vectors, stores them in Atlas. Skips unchanged chats. |
| `chatvault ingest ... --dry-run` | Counts chats, pieces and tokens without calling any API. |
| `chatvault search "question"` | Finds the chats a question refers to, or says nothing matches. |
| `search --fast` | Skips the reranker (about 0.6 s quicker, a little less accurate). |
| `search --all` | Shows the closest chats even when none is a confident match. |
| `search --source claude` | Searches only Claude (or `chatgpt`) chats. |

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

**How to cut the chats** (11 methods tried, vector search only, 300 answerable questions):

| Cut | Right chat 1st | In top 5 |
|---|---|---|
| Fixed 512 tokens | 90% | 97% |
| One exchange per piece *(default)* | 87% | 97% |
| Exchange with title header | 87% | 97% |
| Messages split by 3-hour gaps | 88% | 97% |
| Whole chat as one piece | 84% | 92% |
| Only your messages | 73% | 93% |

The top methods tie. They separate on the no-answer test below.

**Adding the reranker** (top 10 chats × 3 pieces each):

| | Right chat 1st | In top 5 | "Felt like…" questions, top 5 |
|---|---|---|---|
| Vector search only | 87% | 97% | 85% |
| **+ reranker** *(default)* | **93%** | **97%** | **87%** |

It adds about 0.6 s per search (median) and costs a fraction of a cent.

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

`.gitignore` blocks `.env`, exports, `*.jsonl` and `data/`, so your chats and keys stay out of git.

## Cost

On free tiers, a typical personal library costs nothing:

- **Atlas M0:** free, 512 MB. 1,350 chats used about 80 MB.
- **Voyage:** new accounts get a large free token allowance. Ingesting 1,350 chats used about
  6.8M tokens; each search uses a few hundred.

## Development

```bash
uv run pytest        # every test uses made-up chats; no network
uv run ruff check .
```

Contributions are welcome. Good first areas: more export formats (Gemini, Copilot), a local
embedding option, and a small web UI.

## License

MIT
