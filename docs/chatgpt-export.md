# ChatGPT export structure

Read by `brain/extract/chatgpt.py`. Structure only; no real chat text here.

## Files in the zip

- `conversations-000.json`, `-001.json`, … : the chats, split across files. Each is a JSON list of conversations.
  (Older exports use a single `conversations.json`; the extractor accepts both.)
- `file-*.dat`, `user.json`, `message_feedback.json`, `shared_conversations.json`, … : uploaded files and account
  data. Not read.

## A conversation

| Field | Meaning |
|---|---|
| `id` / `conversation_id` | Same value. Becomes `chatgpt:<id>`. |
| `title` | Chat title. |
| `create_time`, `update_time` | Unix seconds (floats). Converted to UTC ISO. |
| `current_node` | The last message on screen. The start point for walking the chat. |
| `mapping` | `{node_id: {id, parent, message}}`. A tree: edits and regenerations add sibling branches. |

The root node has `message: null`. Nodes in this export carry no `children` list, only `parent`, so the visible chat
is found by walking `parent` links up from `current_node` and reversing.

## A message

- `author.role`: `user` or `assistant` in this export (`system` / `tool` are dropped if they appear).
- `create_time`: Unix seconds.
- `content.content_type`:
  - `text`: `parts` is a list of strings. Kept.
  - `multimodal_text`: `parts` mixes strings with dicts. Strings kept; `audio_transcription` dicts keep their `text`
    (voice chats); `image_asset_pointer` and other media dicts are counted and dropped.
  - `thoughts`, `reasoning_recap`: the model's hidden reasoning ("Thought for 5s"). Dropped.
- `metadata.attachments`: `[{id, name, mime_type, size, …}]`. Only name and type are kept; bodies are opaque `.dat`
  files.

## Clean-up

Web-search answers embed citation markers in private-use characters: `U+E200 cite U+E202 turn0search0 … U+E201`.
Whole spans are removed; any leftover `U+E200`–`U+E206` characters (cut-off spans) are stripped.
