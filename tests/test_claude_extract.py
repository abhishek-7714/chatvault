"""Tests for chatvault.extract.claude.

All fixtures are synthetic. They copy the *structure* of a Claude.ai export
(see docs/notes/01-claude-export.md) and never contain real chat text.
"""

import json
import zipfile
from collections import Counter

import pytest

from chatvault.extract import claude
from chatvault.extract.claude import ROOT_PARENT

# --- fixture builders -------------------------------------------------------


def text_block(text):
    return {
        "start_timestamp": None,
        "stop_timestamp": None,
        "flags": None,
        "type": "text",
        "text": text,
        "citations": [],
    }


def thinking_block(text="synthetic reasoning"):
    return {
        "start_timestamp": "2025-01-01T00:00:00Z",
        "stop_timestamp": "2025-01-01T00:00:01Z",
        "flags": None,
        "type": "thinking",
        "thinking": text,
        "summaries": [],
        "cut_off": False,
        "truncated": False,
        "hidden": False,
        "thinking_hidden": False,
        "alternative_display_type": None,
        "signature": None,
    }


def tool_use_block(tool_id="toolu_1"):
    return {"type": "tool_use", "id": tool_id, "name": "bash_tool", "input": {"cmd": "ls"}}


def tool_result_block(tool_id="toolu_1"):
    # Nested "text" items inside a tool_result must NOT be picked up as text blocks.
    return {
        "type": "tool_result",
        "tool_use_id": tool_id,
        "name": "bash_tool",
        "content": [{"type": "text", "text": "synthetic tool output"}],
        "is_error": False,
    }


def injected_block():
    return {
        "type": "injected_prompt_block",
        "prompt": "synthetic injected context",
        "injection_source": "date_note",
        "initial_turn_only": False,
        "skip_on_truncated_continuation": False,
    }


def token_budget_block():
    return {"type": "token_budget", "remaining": None}


def msg(uuid, parent, sender, created_at, blocks, attachments=()):
    joined = "".join(b["text"] for b in blocks if b["type"] == "text")
    return {
        "uuid": uuid,
        "text": joined,
        "content": list(blocks),
        "sender": sender,
        "created_at": created_at,
        "updated_at": created_at,
        "attachments": list(attachments),
        "files": [],
        "parent_message_uuid": parent,
    }


def conv(uuid, messages, created_at="2025-01-01T09:00:00.000000Z", name="Synthetic", summary=""):
    return {
        "uuid": uuid,
        "name": name,
        "summary": summary,
        "created_at": created_at,
        "updated_at": created_at,
        "account": {"uuid": "acct-0000"},
        "chat_messages": messages,
    }


def ids(messages):
    return [m["uuid"] for m in messages]


# --- canned conversations ---------------------------------------------------


def linear_conv():
    return conv(
        "c-linear",
        [
            msg("m1", ROOT_PARENT, "human", "2025-01-01T10:00:00Z", [text_block("alpha question")]),
            msg("m2", "m1", "assistant", "2025-01-01T10:00:05Z", [text_block("alpha answer")]),
            msg("m3", "m2", "human", "2025-01-01T10:01:00Z", [text_block("beta question")]),
            msg("m4", "m3", "assistant", "2025-01-01T10:01:05Z", [text_block("beta answer")]),
        ],
    )


def branch_conv():
    """b3 was edited: the user rewrote it as b3x, so b3/b4 are an abandoned branch.

    b1 -> b2 -> b3  -> b4         (abandoned, older)
              \\-> b3x -> b4x     (kept, newest leaf)
    """
    return conv(
        "c-branch",
        created_at="2025-02-01T09:00:00Z",
        messages=[
            msg("b1", ROOT_PARENT, "human", "2025-02-01T10:00:00Z", [text_block("first ask")]),
            msg("b2", "b1", "assistant", "2025-02-01T10:00:05Z", [text_block("first reply")]),
            msg("b3", "b2", "human", "2025-02-01T10:01:00Z", [text_block("original follow-up")]),
            msg("b4", "b3", "assistant", "2025-02-01T10:01:05Z", [text_block("reply to original")]),
            msg("b3x", "b2", "human", "2025-02-01T10:02:00Z", [text_block("edited follow-up")]),
            msg("b4x", "b3x", "assistant", "2025-02-01T10:02:05Z", [text_block("reply to edit")]),
        ],
    )


def two_roots_conv():
    """The very first message was edited, so there are two root messages."""
    return conv(
        "c-roots",
        created_at="2025-03-01T09:00:00Z",
        messages=[
            msg("r1", ROOT_PARENT, "human", "2025-03-01T10:00:00Z", [text_block("first opener")]),
            msg("r2", "r1", "assistant", "2025-03-01T10:00:05Z", [text_block("reply to first")]),
            msg("s1", ROOT_PARENT, "human", "2025-03-01T10:05:00Z", [text_block("second opener")]),
            msg("s2", "s1", "assistant", "2025-03-01T10:05:05Z", [text_block("reply to second")]),
        ],
    )


def mixed_blocks_conv():
    """Thinking/tool/injected blocks, an attachment, and a tool-only message."""
    attachment = {
        "file_name": "notes.txt",
        "file_size": 42,
        "file_type": "text/plain",
        "extracted_content": "synthetic attachment body",
    }
    return conv(
        "c-mixed",
        [
            msg(
                "x1",
                ROOT_PARENT,
                "human",
                "2025-04-01T10:00:00+05:30",
                [injected_block(), text_block("  please read this  ")],
                attachments=[attachment],
            ),
            msg(
                "x2",
                "x1",
                "assistant",
                "2025-04-01T10:00:10+05:30",
                [thinking_block(), tool_use_block(), tool_result_block(), token_budget_block()],
            ),
            msg(
                "x3",
                "x2",
                "assistant",
                "2025-04-01T10:00:20+05:30",
                [text_block("part one"), tool_use_block("toolu_2"), text_block("part two")],
            ),
        ],
    )


def empty_conv():
    return conv("c-empty", [])


def write_export(tmp_path, conversations, name="conversations-000.zip"):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("conversations.json", json.dumps(conversations))
    return path


# --- to_utc -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2025-01-01T10:00:00Z", "2025-01-01T10:00:00Z"),
        ("2025-01-01T10:00:00.123456Z", "2025-01-01T10:00:00.123456Z"),
        ("2025-04-01T10:00:00+05:30", "2025-04-01T04:30:00Z"),
        ("2025-01-01T10:00:00", "2025-01-01T10:00:00Z"),  # naive -> assumed UTC
    ],
)
def test_to_utc(raw, expected):
    assert claude.to_utc(raw) == expected


# --- main_line (the tree walk) ----------------------------------------------


def test_main_line_linear_keeps_everything_in_order():
    assert ids(claude.main_line(linear_conv()["chat_messages"])) == ["m1", "m2", "m3", "m4"]


def test_main_line_drops_abandoned_branch():
    assert ids(claude.main_line(branch_conv()["chat_messages"])) == ["b1", "b2", "b3x", "b4x"]


def test_main_line_two_roots_follows_newest():
    assert ids(claude.main_line(two_roots_conv()["chat_messages"])) == ["s1", "s2"]


def test_main_line_ignores_array_order():
    shuffled = list(reversed(branch_conv()["chat_messages"]))
    assert ids(claude.main_line(shuffled)) == ["b1", "b2", "b3x", "b4x"]


def test_main_line_stops_at_unknown_parent():
    messages = [
        msg("o2", "missing-parent", "assistant", "2025-05-01T10:00:05Z", [text_block("orphan")]),
        msg("o3", "o2", "human", "2025-05-01T10:00:10Z", [text_block("after orphan")]),
    ]
    assert ids(claude.main_line(messages)) == ["o2", "o3"]


# --- block filtering --------------------------------------------------------


def test_kept_text_keeps_only_top_level_text_blocks_and_counts_drops():
    drops = Counter()
    m = mixed_blocks_conv()["chat_messages"][1]  # thinking + tool_use + tool_result + budget
    assert claude.kept_text(m, drops) == ""
    assert drops == Counter(
        {"block:thinking": 1, "block:tool_use": 1, "block:tool_result": 1, "block:token_budget": 1}
    )


def test_kept_text_joins_blocks_with_blank_line():
    drops = Counter()
    m = mixed_blocks_conv()["chat_messages"][2]
    assert claude.kept_text(m, drops) == "part one\n\npart two"
    assert drops == Counter({"block:tool_use": 1})


# --- extract_conversation ---------------------------------------------------


def test_extract_conversation_shape_ids_and_times():
    drops = Counter()
    ep = claude.extract_conversation(linear_conv(), drops)
    assert ep["id"] == "claude:c-linear"
    assert ep["source"] == "claude"
    assert ep["created_at"] == "2025-01-01T09:00:00Z"
    assert [m["id"] for m in ep["messages"]] == ["claude:m1", "claude:m2", "claude:m3", "claude:m4"]
    assert [m["role"] for m in ep["messages"]] == ["user", "assistant", "user", "assistant"]
    assert ep["messages"][0] == {
        "id": "claude:m1",
        "role": "user",
        "created_at": "2025-01-01T10:00:00Z",
        "text": "alpha question",
        "attachments": [],
        "documents": [],
    }
    assert drops == Counter()


def test_extract_conversation_attachments_kept_separate_from_text():
    ep = claude.extract_conversation(mixed_blocks_conv(), Counter())
    first = ep["messages"][0]
    assert first["text"] == "please read this"
    assert "synthetic attachment body" not in first["text"]
    assert first["attachments"] == [
        {"file_name": "notes.txt", "file_type": "text/plain", "text": "synthetic attachment body"}
    ]
    assert first["created_at"] == "2025-04-01T04:30:00Z"  # message time, converted to UTC


def test_extract_conversation_drops_textless_message_and_counts():
    drops = Counter()
    ep = claude.extract_conversation(mixed_blocks_conv(), drops)
    assert [m["id"] for m in ep["messages"]] == ["claude:x1", "claude:x3"]
    assert drops["message:no_text"] == 1
    assert drops["block:injected_prompt_block"] == 1


def test_extract_conversation_counts_textless_message_with_attachment_separately():
    attachment = {"file_name": "a.txt", "file_size": 1, "file_type": "text/plain",
                  "extracted_content": "synthetic"}
    c = conv("c-att", [
        msg("a1", ROOT_PARENT, "human", "2025-06-01T10:00:00Z", [], attachments=[attachment]),
        msg("a2", "a1", "assistant", "2025-06-01T10:00:05Z", [text_block("got it")]),
    ])
    drops = Counter()
    ep = claude.extract_conversation(c, drops)
    assert [m["id"] for m in ep["messages"]] == ["claude:a2"]
    assert drops["message:no_text_with_attachments"] == 1
    assert drops["message:no_text"] == 0


def test_extract_conversation_counts_off_main_line_messages():
    drops = Counter()
    claude.extract_conversation(branch_conv(), drops)
    assert drops["message:off_main_line"] == 2


def test_extract_conversation_empty_is_dropped():
    drops = Counter()
    assert claude.extract_conversation(empty_conv(), drops) is None
    assert drops == Counter({"conversation:empty": 1})


def test_extract_conversation_with_no_kept_messages_is_dropped():
    c = conv("c-tools", [
        msg("t1", ROOT_PARENT, "assistant", "2025-07-01T10:00:00Z", [tool_use_block()]),
    ])
    drops = Counter()
    assert claude.extract_conversation(c, drops) is None
    assert drops["conversation:no_kept_messages"] == 1


# --- end to end from a zip ---------------------------------------------------


def test_run_reads_zip_and_writes_sorted_jsonl(tmp_path):
    export = tmp_path / "export"
    export.mkdir()
    write_export(export, [branch_conv(), empty_conv(), linear_conv(), two_roots_conv()])
    out = tmp_path / "extracted" / "claude.jsonl"

    written, drops = claude.run(export, out)

    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert written == 3 == len(lines)
    assert [ep["id"] for ep in lines] == ["claude:c-linear", "claude:c-branch", "claude:c-roots"]
    assert drops["conversation:empty"] == 1
    assert drops["message:off_main_line"] == 4  # 2 from the branch, 2 from the old root
    assert not list(out.parent.glob("*.tmp"))


def test_run_reads_every_conversations_zip(tmp_path):
    write_export(tmp_path, [linear_conv()], "conversations-000.zip")
    write_export(tmp_path, [branch_conv()], "conversations-001.zip")
    written, _ = claude.run(tmp_path, tmp_path / "out.jsonl")
    assert written == 2


def test_run_fails_clearly_without_zips(tmp_path):
    with pytest.raises(FileNotFoundError):
        claude.run(tmp_path, tmp_path / "out.jsonl")


# --- generated documents ------------------------------------------------------


def create_file_block(path="/mnt/out/plan.md", text="# synthetic plan", tool_id="toolu_cf"):
    return {
        "type": "tool_use",
        "id": tool_id,
        "name": "create_file",
        "input": {"description": "synthetic", "path": path, "file_text": text},
    }


def write_block(path="/repo/app.py", text="print('synthetic')", tool_id="toolu_w"):
    return {"type": "tool_use", "id": tool_id, "name": "Write",
            "input": {"file_path": path, "content": text}}


def docs_conv():
    return conv(
        "c-docs",
        [
            msg("d1", ROOT_PARENT, "human", "2025-08-01T10:00:00Z", [text_block("make a plan")]),
            # tool-only turn: no text, but it writes a file -> must be kept
            msg("d2", "d1", "assistant", "2025-08-01T10:00:05Z",
                [create_file_block(), tool_result_block("toolu_cf")]),
            msg("d3", "d2", "assistant", "2025-08-01T10:00:09Z",
                [text_block("done"), write_block(), tool_use_block("toolu_x")]),
        ],
    )


def test_documents_captured_separately_from_text():
    ep = claude.extract_conversation(docs_conv(), Counter())
    d2, d3 = ep["messages"][1], ep["messages"][2]
    assert d2["text"] == ""
    assert d2["documents"] == [{
        "id": "claude:d2:doc:0", "path": "/mnt/out/plan.md", "kind": "prose",
        "tool": "create_file", "text": "# synthetic plan",
    }]
    assert d3["text"] == "done"
    assert [(d["tool"], d["kind"], d["path"]) for d in d3["documents"]] == [
        ("Write", "code", "/repo/app.py")]
    assert "synthetic plan" not in d3["text"]


def test_tool_only_message_with_document_is_kept():
    drops = Counter()
    ep = claude.extract_conversation(docs_conv(), drops)
    assert [m["id"] for m in ep["messages"]] == ["claude:d1", "claude:d2", "claude:d3"]
    assert drops["message:no_text"] == 0


def test_document_counts_captured_vs_dropped_blocks():
    drops = Counter()
    claude.extract_conversation(docs_conv(), drops)
    assert drops["captured:document:create_file"] == 1
    assert drops["captured:document:Write"] == 1
    assert drops["block:tool_use"] == 1  # only the unregistered bash_tool call
    assert drops["block:tool_result"] == 1


def test_empty_document_counted_not_kept():
    c = conv("c-emptydoc", [
        msg("e1", ROOT_PARENT, "human", "2025-08-02T10:00:00Z", [text_block("go")]),
        msg("e2", "e1", "assistant", "2025-08-02T10:00:05Z", [create_file_block(text="   ")]),
    ])
    drops = Counter()
    ep = claude.extract_conversation(c, drops)
    assert [m["id"] for m in ep["messages"]] == ["claude:e1"]
    assert drops["document:empty:create_file"] == 1
    assert drops["message:no_text"] == 1


@pytest.mark.parametrize(
    ("path", "kind"),
    [("a.md", "prose"), ("b.TEX", "prose"), ("c.html", "markup"), ("d.py", "code"),
     ("e.json", "data"), ("noext", "other"), ("f.weird", "other"), ("", "other")],
)
def test_document_kind_from_extension(path, kind):
    assert claude.document_kind(path) == kind


def test_register_new_document_tool(monkeypatch):
    monkeypatch.setattr(claude, "DOCUMENT_TOOLS", dict(claude.DOCUMENT_TOOLS))

    @claude.document_tool("synthetic_tool")
    def _synthetic(inp):
        return inp["where"], inp["body"]

    block = {"type": "tool_use", "id": "t", "name": "synthetic_tool",
             "input": {"where": "x.txt", "body": "hello"}}
    m = msg("n1", ROOT_PARENT, "assistant", "2025-08-03T10:00:00Z", [block])
    drops = Counter()
    docs = claude.documents(m, drops)
    assert [(d["tool"], d["path"], d["text"]) for d in docs] == [("synthetic_tool", "x.txt", "hello")]
    assert drops["captured:document:synthetic_tool"] == 1


# --- keep only the newest version of each file ---------------------------------


def doc(doc_id, path):
    return {"id": doc_id, "path": path, "kind": "prose", "tool": "create_file", "text": "v"}


def kept(msg_id, docs, text=""):
    return {"id": msg_id, "role": "assistant", "created_at": "2025-09-01T10:00:00Z",
            "text": text, "attachments": [], "documents": docs}


def test_older_versions_finds_files_rewritten_later():
    messages = [
        kept("m1", [doc("m1:doc:0", "plan.md"), doc("m1:doc:1", "app.py")]),
        kept("m2", [doc("m2:doc:0", "plan.md")]),
        kept("m3", [doc("m3:doc:0", "plan.md")]),
    ]
    assert claude.older_versions(messages) == {"m1:doc:0", "m2:doc:0"}


def test_older_versions_same_message_twice_keeps_the_last():
    messages = [kept("m1", [doc("m1:doc:0", "a.md"), doc("m1:doc:1", "a.md")])]
    assert claude.older_versions(messages) == {"m1:doc:0"}


def test_older_versions_ignores_empty_paths():
    messages = [kept("m1", [doc("m1:doc:0", "")]), kept("m2", [doc("m2:doc:0", "")])]
    assert claude.older_versions(messages) == set()


def test_older_versions_nothing_to_do():
    assert claude.older_versions([kept("m1", []), kept("m2", [doc("m2:doc:0", "x.md")])]) == set()


def test_extract_drops_old_versions_and_counts_them():
    c = conv("c-rewrite", [
        msg("v1", ROOT_PARENT, "human", "2025-09-01T10:00:00Z", [text_block("draft it")]),
        msg("v2", "v1", "assistant", "2025-09-01T10:00:05Z",
            [text_block("first try"), create_file_block("/out/plan.md", "# v1", "t1")]),
        msg("v3", "v2", "human", "2025-09-01T10:01:00Z", [text_block("change it")]),
        msg("v4", "v3", "assistant", "2025-09-01T10:01:05Z",
            [create_file_block("/out/plan.md", "# v2", "t2")]),
    ])
    drops = Counter()
    ep = claude.extract_conversation(c, drops)
    by_id = {m["id"]: m for m in ep["messages"]}
    assert by_id["claude:v2"]["documents"] == []          # old version removed
    assert by_id["claude:v2"]["text"] == "first try"      # but the words stay
    assert [d["text"] for d in by_id["claude:v4"]["documents"]] == ["# v2"]
    assert drops["document:older_version"] == 1


def test_message_left_empty_after_removing_old_version_is_dropped():
    c = conv("c-rewrite2", [
        msg("w1", ROOT_PARENT, "human", "2025-09-02T10:00:00Z", [text_block("make it")]),
        msg("w2", "w1", "assistant", "2025-09-02T10:00:05Z",
            [create_file_block("/out/a.md", "# old", "t1")]),          # no words, only a file
        msg("w3", "w2", "assistant", "2025-09-02T10:00:09Z",
            [text_block("fixed"), create_file_block("/out/a.md", "# new", "t2")]),
    ])
    drops = Counter()
    ep = claude.extract_conversation(c, drops)
    assert [m["id"] for m in ep["messages"]] == ["claude:w1", "claude:w3"]
    assert drops["message:only_older_versions"] == 1
