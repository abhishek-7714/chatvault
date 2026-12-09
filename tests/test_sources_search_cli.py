"""Format detection, search, reranking and CLI tests. Synthetic data only; no network."""

import io
import json
import zipfile
from datetime import UTC, datetime

import pytest

from chatvault import cli, sources, voyage
from chatvault.search import ChatHit, group_chats, rerank, search
from tests.test_chatgpt_extract import conv as gpt_conv
from tests.test_chatgpt_extract import node
from tests.test_claude_extract import linear_conv

# --- export builders ---------------------------------------------------------


def chatgpt_zip(tmp_path, name="export.zip"):
    c = gpt_conv([node("r", None), node("u", "r", "user", "how do kites fly"),
                  node("a", "u", "assistant", "wind under the sail")], "a")
    p = tmp_path / name
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("conversations-000.json", json.dumps([c]))
    return p


def claude_parts_folder(tmp_path):
    folder = tmp_path / "claude"
    folder.mkdir()
    with zipfile.ZipFile(folder / "conversations-000.zip", "w") as z:
        z.writestr("conversations.json", json.dumps([linear_conv()]))
    return folder


def claude_nested_zip(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("conversations.json", json.dumps([linear_conv()]))
    p = tmp_path / "claude-download.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("conversations-000.zip", inner.getvalue())
        z.writestr("memories-000.zip", b"")
    return p


def claude_classic_zip(tmp_path):
    p = tmp_path / "data-2024.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("conversations.json", json.dumps([linear_conv()]))
        z.writestr("users.json", "[]")
    return p


# --- detection and loading ---------------------------------------------------


def test_detects_every_export_shape(tmp_path):
    assert sources.detect(chatgpt_zip(tmp_path)) == "chatgpt"
    assert sources.detect(claude_parts_folder(tmp_path)) == "claude"
    assert sources.detect(claude_nested_zip(tmp_path)) == "claude"
    assert sources.detect(claude_classic_zip(tmp_path)) == "claude"  # same file name as old ChatGPT
    assert sources.detect(tmp_path / "x.jsonl") == "jsonl"


def test_rejects_unknown_files(tmp_path):
    junk = tmp_path / "notes.txt"
    junk.write_text("hello")
    with pytest.raises(ValueError):
        sources.detect(junk)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError):
        sources.detect(empty)


@pytest.mark.parametrize("build", [claude_parts_folder, claude_nested_zip, claude_classic_zip])
def test_loads_claude_from_any_shape(tmp_path, build):
    convs = list(sources.load(build(tmp_path)))
    assert len(convs) == 1 and convs[0].source == "claude" and convs[0].messages


def test_extract_then_load_jsonl_round_trip(tmp_path):
    out = tmp_path / "out" / "chats.jsonl"
    kind, n, _ = sources.extract_to_jsonl(chatgpt_zip(tmp_path), out)
    assert (kind, n) == ("chatgpt", 1)
    [c] = list(sources.load(out))
    assert c.id == "chatgpt:c1" and c.messages[0].text == "how do kites fly"


# --- search ------------------------------------------------------------------


def hit(cid, text, score, title="T"):
    return {"conversation_id": cid, "text": text, "score": score, "title": title,
            "source": "claude", "start_at": datetime(2025, 1, 1, tzinfo=UTC)}


def test_group_chats_ranks_by_best_piece_and_keeps_piece_order():
    chats = group_chats([hit("a", "a1", .9), hit("b", "b1", .8), hit("a", "a2", .7)])
    assert [c.conversation_id for c in chats] == ["a", "b"]
    assert chats[0].pieces == ["a1", "a2"] and abs(chats[0].score - 0.8) < 1e-9  # Atlas .9 = cosine .8


def test_rerank_reorders_top_chats_only_and_caps_pieces():
    chats = [ChatHit(c, c, "x", None, 0, [f"{c}{i}" for i in range(5)]) for c in "abc"]
    seen = []

    def score(q, docs):
        seen.extend(docs)
        return [1.0 if d.startswith("b") else 0.0 for d in docs]

    out = rerank("q", chats, score, top_chats=2, pieces_per_chat=3)
    assert [c.conversation_id for c in out] == ["b", "a", "c"]  # c untouched, stays last
    assert seen == ["a0", "a1", "a2", "b0", "b1", "b2"]


class FakePieces:
    def __init__(self, rows):
        self.rows, self.pipelines = rows, []

    def aggregate(self, pipeline):
        self.pipelines.append(pipeline)
        return iter(self.rows)


def test_search_builds_vector_query_with_filter():
    pieces = FakePieces([hit("a", "a1", .9), hit("b", "b1", .5)])
    out = search("kites", pieces, lambda qs: [[0.1, 0.2]], limit=1, source="chatgpt")
    stage = pieces.pipelines[0][0]["$vectorSearch"]
    assert stage["filter"] == {"source": "chatgpt"} and stage["path"] == "embedding"
    assert [c.conversation_id for c in out] == ["a"]


# --- Voyage reranker ---------------------------------------------------------


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_reranker_returns_scores_in_document_order():
    sent = {}

    def opener(req, timeout):
        sent.update(json.loads(req.data), url=req.full_url)
        return FakeResp(json.dumps({"data": [{"index": 1, "relevance_score": .9},
                                             {"index": 0, "relevance_score": .2}],
                                    "usage": {"total_tokens": 5}}).encode())

    r = voyage.VoyageReranker(key="k", opener=opener)
    assert r("q", ["x", "y"]) == [.2, .9]
    assert sent["url"].endswith("/rerank") and sent["documents"] == ["x", "y"]
    assert r("q", []) == []


def test_api_url_follows_env(monkeypatch):
    monkeypatch.setenv("VOYAGE_API_URL", "https://ai.mongodb.com/v1/")
    assert voyage.api_url() == "https://ai.mongodb.com/v1"
    monkeypatch.delenv("VOYAGE_API_URL")
    assert voyage.api_url() == voyage.VOYAGE_PLATFORM_URL


# --- CLI ---------------------------------------------------------------------


def test_cli_extract_runs_offline(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no .env here
    out = tmp_path / "chats.jsonl"
    assert cli.main(["extract", str(chatgpt_zip(tmp_path)), "--out", str(out)]) == 0
    assert "chatgpt: wrote 1 conversations" in capsys.readouterr().out
    assert out.exists()


def test_cli_reports_bad_input_cleanly(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bad = tmp_path / "x.txt"
    bad.write_text("nope")
    assert cli.main(["extract", str(bad), "--out", str(tmp_path / "o.jsonl")]) == 2
    assert "chatvault:" in capsys.readouterr().err


def test_confident_cutoff_returns_nothing_for_weak_best_match():
    from chatvault.search import ChatHit, atlas_to_cosine, confident
    strong = [ChatHit("a", "A", "claude", None, 0.6), ChatHit("b", "B", "claude", None, 0.2)]
    weak = [ChatHit("c", "C", "claude", None, 0.3)]
    assert confident(strong, 0.43) == strong
    assert confident(weak, 0.43) == [] and confident(weak, None) == weak
    assert abs(atlas_to_cosine(0.715) - 0.43) < 1e-9


def test_init_config_is_private_and_picks_voyage_endpoint(tmp_path):
    import stat

    from chatvault.cli import config_lines, write_private
    atlas = config_lines("mongodb+srv://u:p@c.example.net/", "al-test")
    assert "VOYAGE_API_URL=https://ai.mongodb.com/v1" in atlas and "MONGODB_DB=chatvault" in atlas
    assert not any(x.startswith("VOYAGE_API_URL") for x in config_lines("mongodb://x", "pa-test"))
    f = tmp_path / "deep" / ".env"
    write_private(f, atlas)
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and "al-test" in f.read_text()


def test_init_refuses_to_overwrite_without_force(tmp_path, monkeypatch, capsys):
    from chatvault.cli import main
    cfg = tmp_path / ".env"
    cfg.write_text("MONGODB_URI=keep\n")
    monkeypatch.setenv("CHATVAULT_CONFIG", str(cfg))
    assert main(["init"]) == 1 and cfg.read_text() == "MONGODB_URI=keep\n"
    assert "--force" in capsys.readouterr().out


def test_search_json_output(monkeypatch, capsys):
    import json as _json
    from datetime import UTC, datetime

    from chatvault import cli, search
    hit = search.ChatHit("claude:k1", "Kite tails", "claude", datetime(2025, 3, 1, tzinfo=UTC),
                         0.9, ["p1", "p2", "p3", "p4"])
    monkeypatch.setattr(search, "search", lambda *a, **k: [hit])
    monkeypatch.setattr("chatvault.store.connect_db", lambda **k: {"pieces": None})
    monkeypatch.setattr("chatvault.voyage.VoyageEmbedder", lambda **k: None)
    args = cli.build_parser().parse_args(["search", "kite", "--json", "--fast"])
    assert cli.cmd_search(args) == 0
    out = _json.loads(capsys.readouterr().out)
    assert out[0]["title"] == "Kite tails" and out[0]["date"] == "2025-03-01" and len(out[0]["pieces"]) == 3
