"""Ingestor + Voyage client tests. Synthetic chats; no network, no database."""

import io
import json
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest

from chatvault import store as cloud_store
from chatvault import voyage
from chatvault.ingest import fingerprint, ingest, load_env
from chatvault.models import Conversation, Message

T0 = datetime(2025, 1, 1, tzinfo=UTC)


def conv(cid, *texts, source="claude", title="Synthetic"):
    roles = ["user", "assistant"]
    msgs = tuple(Message(f"{cid}-m{i}", roles[i % 2], T0 + timedelta(minutes=i), t)
                 for i, t in enumerate(texts))
    return Conversation(cid, source, title, "", T0, T0 + timedelta(hours=1), msgs)


class FakeStore:
    def __init__(self):
        self.chats, self.pieces, self.calls = {}, {}, []

    def fingerprints(self, ids):
        return {i: self.chats[i]["fingerprint"] for i in ids if i in self.chats}

    def replace_chat(self, chat, pieces):
        self.calls.append(chat["_id"])
        self.pieces = {k: v for k, v in self.pieces.items() if v["conversation_id"] != chat["_id"]}
        self.pieces.update({p["_id"]: p for p in pieces})
        self.chats[chat["_id"]] = chat


class FakeEmbedder:
    def __init__(self):
        self.requests = []

    def __call__(self, texts):
        self.requests.append(list(texts))
        return [[float(len(t)), 1.0] for t in texts]


def run(convs, store, emb, **kw):
    return ingest(convs, store, emb, model="m1", log=lambda _: None, **kw)


def test_new_chats_are_chunked_embedded_and_stored():
    store, emb = FakeStore(), FakeEmbedder()
    r = run([conv("c1", "q1", "a1", "q2", "a2"), conv("c2", "hello", "hi")], store, emb)
    assert (r.written, r.skipped, r.pieces) == (2, 0, 3)
    p = store.pieces["exchange:c1:0"]
    assert p["text"] == "User: q1\n\nAssistant: a1"
    assert p["embedding"] == [float(len(p["text"])), 1.0]  # vector lines up with its text
    assert p["conversation_id"] == "c1" and p["source"] == "claude" and p["model"] == "m1"
    assert store.chats["c1"]["piece_count"] == 2


def test_second_run_skips_unchanged_chats_and_sends_nothing():
    store, emb = FakeStore(), FakeEmbedder()
    chats = [conv("c1", "q", "a"), conv("c2", "x", "y")]
    run(chats, store, emb)
    emb2 = FakeEmbedder()
    r = run(chats, store, emb2)
    assert (r.written, r.skipped) == (0, 2) and emb2.requests == []


def test_changed_chat_is_redone_and_old_pieces_removed():
    store, emb = FakeStore(), FakeEmbedder()
    run([conv("c1", "q1", "a1", "q2", "a2")], store, emb)
    r = run([conv("c1", "q1", "a1 edited")], store, emb)
    assert r.written == 1
    assert sorted(store.pieces) == ["exchange:c1:0"]
    assert "edited" in store.pieces["exchange:c1:0"]["text"]


def test_model_or_strategy_change_redoes_everything():
    store = FakeStore()
    chats = [conv("c1", "q", "a")]
    run(chats, store, FakeEmbedder())
    assert ingest(chats, store, FakeEmbedder(), model="m2", log=lambda _: None).written == 1
    assert run(chats, store, FakeEmbedder(), strategy="message").written == 1


def test_dry_run_counts_but_writes_and_sends_nothing():
    store = FakeStore()
    r = run([conv("c1", "q", "a")], store, None)
    assert r.pieces == 1 and r.changed_ids == ["c1"] and r.written == 0 and store.calls == []


def test_rounds_write_as_they_go():
    store, emb = FakeStore(), FakeEmbedder()
    run([conv(f"c{i}", "q", "a") for i in range(5)], store, emb, round_size=2)
    assert len(emb.requests) == 3 and len(store.chats) == 5


def test_fingerprint_depends_on_text_order_model_and_strategy():
    base = fingerprint(["a", "b"], "m", "s")
    assert base == fingerprint(["a", "b"], "m", "s")
    assert len({base, fingerprint(["b", "a"], "m", "s"), fingerprint(["ab"], "m", "s"),
                fingerprint(["a", "b"], "m2", "s"), fingerprint(["a", "b"], "m", "s2")}) == 5


def test_binary_vector_round_trip():
    v = [0.25, -1.5, 3.0]
    b = cloud_store.to_binary(v)
    assert len(bytes(b)) == 2 + 4 * 3  # 2-byte header, 4 bytes per number
    assert cloud_store.from_binary(b) == v


def test_load_env_sets_missing_only(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# note\nA_TEST_KEY=one\nB_TEST_KEY='two'\n")
    monkeypatch.setenv("A_TEST_KEY", "keep")
    monkeypatch.delenv("B_TEST_KEY", raising=False)
    load_env(f)
    import os
    assert os.environ["A_TEST_KEY"] == "keep" and os.environ["B_TEST_KEY"] == "two"


# --- Voyage client -----------------------------------------------------------

class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("u", code, "err", headers, io.BytesIO(b"nope"))


def test_embedder_sends_request_and_orders_by_index():
    sent = {}

    def opener(req, timeout):
        sent.update(json.loads(req.data), auth=req.headers["Authorization"])
        return FakeResp(json.dumps({"data": [{"index": 1, "embedding": [2.0]},
                                             {"index": 0, "embedding": [1.0]}],
                                    "usage": {"total_tokens": 7}}).encode())

    e = voyage.VoyageEmbedder(key="k", opener=opener)
    assert e(["a", "b"]) == [[1.0], [2.0]]
    assert sent["input_type"] == "document" and sent["model"] == "voyage-4"
    assert sent["auth"] == "Bearer k" and e.tokens_used == 7


def test_post_retries_rate_limit_then_succeeds():
    waits, attempts = [], iter([http_error(429, "3"), http_error(503), None])

    def opener(req, timeout):
        err = next(attempts)
        if err:
            raise err
        return FakeResp(b'{"ok": 1}')

    assert voyage.post("/x", {}, "k", opener=opener, sleep=waits.append) == {"ok": 1}
    assert waits == [3.0, 4]


def test_post_does_not_retry_bad_request():
    def opener(req, timeout):
        raise http_error(400)

    with pytest.raises(voyage.VoyageError, match="HTTP 400"):
        voyage.post("/x", {}, "k", opener=opener, sleep=lambda s: None)
