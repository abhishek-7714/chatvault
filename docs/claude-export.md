# 01 — Claude.ai export: structure of `conversations.json`

Source: `data/export-2026-12-07/conversations-000.zip` (export created 2026-12-07T10:30:36Z).
Inspected in place with `zipfile` + `json`; nothing extracted to disk.
This note contains structure and counts only — no conversation text, titles, or summaries.

## Size

| | bytes |
|---|---|
| compressed (zip) | 36,275,807 (~35 MB) |
| uncompressed `conversations.json` | 156,434,328 (~149 MB) |

One JSON array; `json.load` on the whole file is fine at this size (stdlib only).

## Shape

```
[ conversation, ... ]            # 536 items
conversation.chat_messages[]     # 10,945 messages total
message.content[]                # typed blocks
message.attachments[] / files[]  # uploads
```

### Conversation keys (all present on all 536)

| key | type | meaning | why it matters for episodic search |
|---|---|---|---|
| `uuid` | str | stable conversation id | primary key; links an episode back to its source, survives re-exports so re-indexing can be incremental |
| `name` | str | title (auto or user-set); 10 are empty | cheap high-signal label for result lists; can't be relied on alone |
| `summary` | str | Claude-generated summary; 34 are empty | ready-made episode gist — good for coarse retrieval / reranking, but must be treated as derived, not ground truth |
| `created_at` | ISO-8601 str | when the episode began | the "when" axis of episodic memory: time filters, recency weighting, "what was I doing in August" |
| `updated_at` | ISO-8601 str | last activity | distinguishes long-running threads from one-offs; drives incremental re-indexing |
| `account` | object `{uuid}` | owning account | constant for one user; ignore for search, useful only for multi-account merges |
| `chat_messages` | array | the messages | the episode body |

### Message keys (all present on all 10,945)

| key | type | meaning | why it matters |
|---|---|---|---|
| `uuid` | str | message id | addressable unit for chunking and citing back to a turn |
| `parent_message_uuid` | str | parent in the message tree | reconstructs the conversation as a tree (see Branches) |
| `sender` | `human` / `assistant` | who spoke | lets search weight "what I said/asked" vs "what I was told"; 5,476 human / 5,469 assistant |
| `text` | str | flattened plain text of the message | simplest thing to index; equals the joined `text` blocks in 8,769 / 10,945 messages, so it is a *lossy* view (omits thinking, tool calls/results, documents) |
| `content` | array of blocks | the structured message | the faithful representation; choose which block types to index |
| `created_at` / `updated_at` | ISO-8601 str | message timestamps | fine-grained time; ordering within an episode; gaps between turns can delimit sub-episodes |
| `attachments` | array `{file_name, file_size, file_type, extracted_content}` | pasted/uploaded docs with extracted text (228 total) | `extracted_content` is searchable context the user brought in — often *why* the conversation happened |
| `files` | array `{file_uuid, file_name}` | file references without content (1,996 total) | names only; useful as metadata facets, not as text |

### Content block types

| type | count | notable fields | index it? |
|---|---|---|---|
| `text` | 13,087 | `text`, `citations`, timestamps (often null) | **yes** — the dialogue |
| `tool_use` | 11,821 | `name`, `input` (object), `integration_name`, `mcp_server_url` | metadata yes (tool names/queries say *what was done*); raw inputs selectively |
| `tool_result` | 11,825 | `tool_use_id`, `content` (array), `is_error` | mostly no — bulky, noisy; maybe errors and short results |
| `thinking` | 7,607 | `thinking`, `summaries`, `cut_off`, `truncated`, `hidden` | optional — model reasoning, not the user's memory; summaries may be a compact option |
| `injected_prompt_block` | 581 | `prompt`, `injection_source` | **no** — system-injected context, not the episode (sources: memory_block_head 156, date_note 124, deferred_tools_delta 113, agent_listing 108, mcp_instructions_delta 56, client_hidden_context 14, melange_tombstone 10) |
| `document` | 175 | `title` (122), `file_uuid` | metadata only (no body here) |
| `token_budget` | 79 | `remaining` (always null) | no |
| `image` | 38 | `file_uuid`, `source` (always null) | metadata only; no pixels in the export |

`tool_use.id` ↔ `tool_result.tool_use_id` pairs calls with results (17 of each have null ids).
Most-used tools: `bash_tool` 2,210, `Bash` 1,248, `WebSearch` 1,221, `view` 1,050, `WebFetch` 839, `Read` 512, `str_replace` 408, `present_files` 381, `Write` 302, `web_search` 284 — note two naming families (claude.ai vs Claude Code style), so normalise before faceting.

## Branches (parent links)

Every message has `parent_message_uuid`, so a conversation is a **tree**, not a list.

- Root sentinel: `00000000-0000-4000-8000-000000000000` — 532 roots across 529 non-empty conversations, so 3 conversations have more than one root (first message edited/retried).
- Dangling parents (pointing outside the conversation): 0.
- 29 conversations contain branch points (40 branch points total; max 7 children under one parent) — from edits and regenerations.
- 32 conversations have more than one leaf.
- The array is already in `created_at` order (0 out-of-order messages), so array order interleaves branches.

Implication: naive array-order concatenation mixes abandoned and kept branches. The extractor should walk the tree and either index the "main line" (root → latest leaf) or index every branch with a `branch` marker. Only ~5% of conversations are affected, so either is cheap.

## Data quality

| check | result |
|---|---|
| conversations | 536 |
| messages | 10,945 (median 7 per conversation, max 361) |
| date range | 2024-11-24 → 2026-12-07 |
| conversations with no messages | 7 |
| conversations with empty title / summary | 10 / 34 |
| messages with empty `text` | 238 — 101 have only empty text blocks, 54 have no blocks, 27 tool_result-only, 16 thinking-only, rest are document/image + empty text |
| missing or unparseable timestamps | 0 (conversation and message `created_at`/`updated_at` all parse) |
| block-level timestamps | often null (e.g. 5,207 / 13,087 text blocks) — use message timestamps instead |

### 10 longest conversations (by message count)

| uuid | created | messages |
|---|---|---|
| 4b39c74f-1b05-40f6-9f53-b80fb8771cb3 | 2026-08-14 | 361 |
| 707bee9b-816a-485c-b90e-e7777eb4766d | 2026-11-24 | 266 |
| b094e99d-975d-4441-bedc-7460fc3e5357 | 2026-10-28 | 211 |
| 6d279b43-1817-4b4c-a247-6a23531c32c9 | 2026-11-24 | 206 |
| 24b8be64-aa92-41eb-bfbb-8fb07e13d190 | 2026-11-29 | 192 |
| 1fa4f146-ffe0-41ef-a4bb-2a3c5681135c | 2026-09-21 | 187 |
| 4e2c4300-a5ce-4821-a21e-e7a675640f82 | 2026-08-29 | 184 |
| 70eb5789-4a41-4439-9064-c001d334b0f8 | 2026-11-13 | 184 |
| 4a121d31-4f3d-44d2-82e1-e98075ba4d39 | 2026-11-16 | 175 |
| eae5d676-c86c-4745-a14a-411ecf9bfc5d | 2026-11-26 | 165 |

Long conversations will need splitting into sub-episodes (by time gaps or topic) rather than one embedding per conversation.

## Manifest comparison

The export manifest lists files only (`total_files: 6`, per-file `category`/`part`/`filename`); it has **no record counts**, so counts can't be cross-checked. All 6 zips passed `unzip -t`.

## Derived artifacts

- `data/index.csv` — `id,title,created_at,message_count` for all 536 conversations (gitignored; contains titles).
