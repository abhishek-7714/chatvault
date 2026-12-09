"""Tests for chatvault.chunk. All conversations are synthetic."""

from datetime import UTC, datetime, timedelta

import pytest

from chatvault.chunk import REGISTRY, Piece, estimate_tokens, get, register
from chatvault.chunk import base as chunk_base
from chatvault.chunk.strategies import exchanges
from chatvault.models import Conversation, Message

T0 = datetime(2025, 1, 1, 10, 0, tzinfo=UTC)


def m(i, role, text, minutes=0.0):
    return Message(id=f"msg-{i}", role=role, created_at=T0 + timedelta(minutes=minutes), text=text)


def conv(messages, title="Synthetic chat", cid="claude:conv-1"):
    return Conversation(
        id=cid, source="claude", title=title, summary="", created_at=T0,
        updated_at=T0, messages=tuple(messages),
    )


def alternating(n_exchanges, text="lorem ipsum"):
    msgs = []
    for i in range(n_exchanges):
        msgs.append(m(2 * i, "user", f"q{i} {text}", minutes=2 * i))
        msgs.append(m(2 * i + 1, "assistant", f"a{i} {text}", minutes=2 * i + 1))
    return msgs


def run(name, c):
    return get(name)(c)


# --- registry ---------------------------------------------------------------

EXPECTED = {
    "fixed-128", "fixed-256", "fixed-512", "fixed-1024", "message", "exchange",
    "exchange-header", "exchange-window-3x2", "time-gap-3h", "user-exchange", "conversation",
}


def test_all_strategies_registered_with_params():
    assert EXPECTED <= set(REGISTRY)
    assert dict(get("fixed-256").params) == {"tokens": 256, "overlap": 0.15}
    assert dict(get("time-gap-3h").params) == {"gap_hours": 3, "max_tokens": 1024}
    assert dict(get("exchange-window-3x2").params) == {"size": 3, "step": 2}


def test_register_new_strategy_without_touching_others(monkeypatch):
    monkeypatch.setattr(chunk_base, "REGISTRY", dict(REGISTRY))
    before = dict(chunk_base.REGISTRY)

    def first_message(c, *, prefix):
        yield Piece(prefix + c.messages[0].text, c.messages[:1])

    s = chunk_base.register("first", first_message, prefix=">> ")
    assert s(conv(alternating(2)))[0].text == ">> q0 lorem ipsum"
    assert {k: v for k, v in chunk_base.REGISTRY.items() if k != "first"} == before


def test_duplicate_name_rejected():
    with pytest.raises(ValueError):
        register("message", lambda c: [])


def test_params_are_read_only():
    with pytest.raises(TypeError):
        get("fixed-256").params["tokens"] = 1


# --- shared chunk properties ------------------------------------------------


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_ids_are_stable_and_sequential(name):
    c = conv(alternating(6, text="x" * 900))
    first, second = run(name, c), run(name, c)
    assert first == second
    assert [ch.id for ch in first] == [f"{name}:claude:conv-1:{i}" for i in range(len(first))]
    for ch in first:
        assert ch.strategy == name and ch.conversation_id == "claude:conv-1"
        assert ch.token_estimate == estimate_tokens(ch.text)
        assert ch.start_at <= ch.end_at
        assert ch.message_ids


def test_estimate_tokens_rounds_up():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abc") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_empty_conversation_gives_no_chunks():
    for name in EXPECTED:
        assert run(name, conv([])) == []


# --- fixed windows ----------------------------------------------------------


def test_fixed_window_size_and_overlap():
    c = conv([m(0, "user", "a" * 3000)])  # rendered: "User: " + 3000 chars = 3006
    chunks = run("fixed-128", c)  # 512 chars, step 512 - 76 = 436
    assert [len(ch.text) for ch in chunks[:-1]] == [512] * (len(chunks) - 1)
    full = "User: " + "a" * 3000
    assert chunks[1].text == full[436 : 436 + 512]
    assert chunks[-1].text.endswith("a")
    assert all(ch.message_ids == ("msg-0",) for ch in chunks)


def test_fixed_window_message_ids_follow_span():
    c = conv([m(0, "user", "a" * 600), m(1, "assistant", "b" * 600, 1)])
    chunks = run("fixed-128", c)
    assert chunks[0].message_ids == ("msg-0",)
    assert ("msg-0", "msg-1") in [ch.message_ids for ch in chunks]
    assert chunks[-1].message_ids == ("msg-1",)


# --- message / exchange family ----------------------------------------------


def test_message_strategy_labels_role():
    chunks = run("message", conv(alternating(1)))
    assert [ch.text for ch in chunks] == ["User: q0 lorem ipsum", "Assistant: a0 lorem ipsum"]


def test_exchanges_grouping_edge_cases():
    msgs = [
        m(0, "assistant", "leading"),
        m(1, "user", "u1", 1), m(2, "user", "u2", 2), m(3, "assistant", "a", 3),
        m(4, "assistant", "a2", 4), m(5, "user", "u3", 5),
    ]
    assert [[x.id for x in ex] for ex in exchanges(tuple(msgs))] == [
        ["msg-0"], ["msg-1", "msg-2", "msg-3", "msg-4"], ["msg-5"],
    ]


def test_exchange_chunk_text_and_times():
    chunks = run("exchange", conv(alternating(2)))
    assert chunks[0].text == "User: q0 lorem ipsum\n\nAssistant: a0 lorem ipsum"
    assert chunks[0].start_at == T0 and chunks[0].end_at == T0 + timedelta(minutes=1)


def test_exchange_header_uses_title_and_exchange_date():
    msgs = alternating(1) + [m(9, "user", "later", minutes=60 * 24 * 3)]
    chunks = run("exchange-header", conv(msgs, title="Garden plans"))
    assert chunks[0].text.startswith("Conversation: Garden plans\nDate: 2025-01-01\n\nUser: q0")
    assert chunks[1].text.startswith("Conversation: Garden plans\nDate: 2025-01-04\n\n")


def test_exchange_header_untitled():
    chunks = run("exchange-header", conv(alternating(1), title="  "))
    assert chunks[0].text.startswith("Conversation: Untitled\n")


@pytest.mark.parametrize(
    ("n", "expected"),
    [(1, [[0]]), (3, [[0, 1, 2]]), (4, [[0, 1, 2], [2, 3]]), (5, [[0, 1, 2], [2, 3, 4]]),
     (6, [[0, 1, 2], [2, 3, 4], [4, 5]])],
)
def test_exchange_window_3x2(n, expected):
    chunks = run("exchange-window-3x2", conv(alternating(n)))
    got = [sorted({int(i.split("-")[1]) // 2 for i in ch.message_ids}) for ch in chunks]
    assert got == expected


def test_user_exchange_keeps_only_user_text():
    msgs = [m(0, "assistant", "leading")] + alternating(2)
    chunks = run("user-exchange", conv(msgs))
    assert [ch.text for ch in chunks] == ["User: q0 lorem ipsum", "User: q1 lorem ipsum"]
    assert all("Assistant" not in ch.text for ch in chunks)


def test_whole_conversation_single_chunk():
    chunks = run("conversation", conv(alternating(3)))
    assert len(chunks) == 1 and len(chunks[0].message_ids) == 6


# --- time gap ---------------------------------------------------------------


def test_time_gap_splits_on_gap_over_3h():
    msgs = [
        m(0, "user", "a", 0), m(1, "assistant", "b", 1),
        m(2, "user", "c", 1 + 180),            # exactly 3h later: same episode
        m(3, "assistant", "d", 1 + 180 + 181),  # > 3h later: new episode
    ]
    chunks = run("time-gap-3h", conv(msgs))
    assert [ch.message_ids for ch in chunks] == [("msg-0", "msg-1", "msg-2"), ("msg-3",)]


def test_time_gap_packs_to_cap_without_cutting_messages():
    msgs = [m(i, "user" if i % 2 == 0 else "assistant", "z" * 1600, i) for i in range(5)]
    chunks = run("time-gap-3h", conv(msgs))
    assert all(ch.token_estimate <= 1024 for ch in chunks)
    assert [len(ch.message_ids) for ch in chunks] == [2, 2, 1]


def test_time_gap_oversized_message_is_its_own_chunk():
    msgs = [m(0, "user", "small"), m(1, "assistant", "y" * 10_000, 1), m(2, "user", "small", 2)]
    chunks = run("time-gap-3h", conv(msgs))
    assert [ch.message_ids for ch in chunks] == [("msg-0",), ("msg-1",), ("msg-2",)]
    assert chunks[1].token_estimate > 1024
