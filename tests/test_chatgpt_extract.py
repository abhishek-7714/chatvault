"""ChatGPT extractor tests. All conversations here are synthetic."""

import json
import zipfile
from collections import Counter

from chatvault.extract import chatgpt
from chatvault.models import load_conversations

T0 = 1_700_000_000.0  # 2023-11-14T22:13:20Z


def node(nid, parent, role=None, text=None, ctype="text", parts=None, t=T0, **meta):
    message = None
    if role:
        message = {
            "id": nid,
            "author": {"role": role},
            "create_time": t,
            "content": {"content_type": ctype, "parts": parts if parts is not None else [text]},
            "metadata": meta,
        }
    return nid, {"id": nid, "parent": parent, "message": message}


def conv(nodes, current, cid="c1", title="Synthetic chat"):
    return {
        "id": cid, "conversation_id": cid, "title": title,
        "create_time": T0, "update_time": T0 + 60,
        "current_node": current, "mapping": dict(nodes),
    }


def extract(c):
    drops = Counter()
    return chatgpt.extract_conversation(c, drops), drops


def test_simple_exchange_shape_and_ids():
    c = conv([node("r", None), node("u", "r", "user", "How do kites fly?"),
              node("a", "u", "assistant", "Wind under the sail.", t=T0 + 5)], "a")
    ep, _ = extract(c)
    assert ep["id"] == "chatgpt:c1" and ep["source"] == "chatgpt"
    assert ep["created_at"] == "2023-11-14T22:13:20Z" and ep["updated_at"] == "2023-11-14T22:14:20Z"
    assert [(m["role"], m["text"]) for m in ep["messages"]] == [
        ("user", "How do kites fly?"), ("assistant", "Wind under the sail.")]
    assert ep["messages"][1]["created_at"] == "2023-11-14T22:13:25Z"


def test_follows_current_branch_and_drops_old_edits():
    c = conv([node("r", None), node("u1", "r", "user", "first try"),
              node("a1", "u1", "assistant", "old answer"),
              node("u2", "r", "user", "edited question"),
              node("a2", "u2", "assistant", "new answer")], "a2")
    ep, drops = extract(c)
    assert [m["text"] for m in ep["messages"]] == ["edited question", "new answer"]
    assert drops["captured:off_branch_messages"] == 2


def test_hidden_thinking_dropped():
    c = conv([node("r", None), node("u", "r", "user", "q"),
              node("th", "u", "assistant", ctype="thoughts", parts=[]),
              node("rr", "th", "assistant", ctype="reasoning_recap", parts=[]),
              node("a", "rr", "assistant", "answer")], "a")
    ep, drops = extract(c)
    assert [m["text"] for m in ep["messages"]] == ["q", "answer"]
    assert drops["message:type:thoughts"] == 1 and drops["message:type:reasoning_recap"] == 1


def test_voice_transcription_kept_images_counted():
    parts = [{"content_type": "audio_transcription", "text": "spoken question"},
             {"content_type": "image_asset_pointer"}, "typed note"]
    c = conv([node("r", None), node("u", "r", "user", ctype="multimodal_text", parts=parts),
              node("a", "u", "assistant", "ok")], "a")
    ep, drops = extract(c)
    assert ep["messages"][0]["text"] == "spoken question\ntyped note"
    assert drops["part:image_asset_pointer"] == 1
    assert drops["captured:voice_transcription"] == 1


def test_image_only_message_dropped():
    c = conv([node("r", None),
              node("u", "r", "user", ctype="multimodal_text", parts=[{"content_type": "image_asset_pointer"}]),
              node("a", "u", "assistant", "nice photo")], "a")
    ep, drops = extract(c)
    assert [m["role"] for m in ep["messages"]] == ["assistant"]
    assert drops["message:empty:user"] == 1


def test_citation_markers_removed():
    raw = "Tides follow the moon.\ue200cite\ue202turn0search0\ue202turn0search3\ue201 See \ue203this\ue204."
    c = conv([node("r", None), node("u", "r", "user", "why tides"),
              node("a", "u", "assistant", raw)], "a")
    ep, _ = extract(c)
    assert ep["messages"][1]["text"] == "Tides follow the moon. See this."


def test_unclosed_citation_marker_stripped():
    assert chatgpt.clean("Done.\ue200cite\ue202turn1") == "Done.citeturn1"


def test_attachment_names_kept_without_text():
    c = conv([node("r", None),
              node("u", "r", "user", "see file", attachments=[{"name": "notes.pdf", "mime_type": "application/pdf"}]),
              node("a", "u", "assistant", "read it")], "a")
    ep, _ = extract(c)
    assert ep["messages"][0]["attachments"] == [
        {"file_name": "notes.pdf", "file_type": "application/pdf", "text": ""}]


def test_other_roles_and_empty_conversations():
    c = conv([node("r", None), node("s", "r", "system", "be nice"), node("t", "s", "tool", "result")], "t")
    ep, drops = extract(c)
    assert ep is None
    assert drops["message:role:system"] == 1 and drops["conversation:no_kept_messages"] == 1


def test_parent_loop_does_not_hang():
    c = conv([node("x", "y", "user", "a"), node("y", "x", "assistant", "b")], "y")
    ep, _ = extract(c)
    assert [m["text"] for m in ep["messages"]] == ["a", "b"]


def test_run_reads_split_files_from_zip_and_writes_sorted_jsonl(tmp_path):
    later = conv([node("r", None), node("u", "r", "user", "later chat")], "u", cid="c2")
    later["create_time"] += 100
    earlier = conv([node("r", None), node("u", "r", "user", "earlier chat")], "u", cid="c1")
    zpath = tmp_path / "export.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("conversations-000.json", json.dumps([later]))
        z.writestr("conversations-001.json", json.dumps([earlier]))
        z.writestr("user.json", "{}")
    out = tmp_path / "out" / "chatgpt.jsonl"
    written, _ = chatgpt.run(zpath, out)
    assert written == 2
    convs = list(load_conversations(out))  # loads into the shared model
    assert [c.id for c in convs] == ["chatgpt:c1", "chatgpt:c2"]
    assert convs[0].messages[0].text == "earlier chat"
