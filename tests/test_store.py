from __future__ import annotations

import threading

from tally.store import Option, Poll, VoteOutcome


def _make(store, **kw):
    p = Poll(question="Q?", options=[Option("A"), Option("B"), Option("C")], creator_id="U0",
             channel_id="C1", **kw)
    store.create_poll(p, now=1000)
    store.set_message(p.id, "C1", "1.1")
    return p


def test_roundtrip(store):
    p = _make(store, anonymous=True, hide_results=True, closes_at=5000)
    got = store.get(p.id)
    assert got.question == "Q?" and [o.text for o in got.options] == ["A", "B", "C"]
    assert got.anonymous and got.hide_results and not got.multiple
    assert got.closes_at == 5000 and got.message_ts == "1.1" and got.created_at == 1000
    assert store.get("nope") is None


def test_single_choice_toggle_and_change(store):
    p = _make(store)
    assert store.toggle_vote(p.id, 0, "U1") is VoteOutcome.ADDED
    assert store.toggle_vote(p.id, 1, "U1") is VoteOutcome.CHANGED
    assert store.votes_by(p.id, "U1") == [1]
    assert store.toggle_vote(p.id, 1, "U1") is VoteOutcome.REMOVED
    assert store.votes_by(p.id, "U1") == []
    assert store.toggle_vote(p.id, 7, "U1") is VoteOutcome.NOT_FOUND
    assert store.toggle_vote("missing", 0, "U1") is VoteOutcome.NOT_FOUND


def test_multiple_with_limit(store):
    p = _make(store, multiple=True, max_choices=2)
    assert store.toggle_vote(p.id, 0, "U1") is VoteOutcome.ADDED
    assert store.toggle_vote(p.id, 1, "U1") is VoteOutcome.ADDED
    assert store.toggle_vote(p.id, 2, "U1") is VoteOutcome.LIMIT_REACHED
    assert store.votes_by(p.id, "U1") == [0, 1]
    got = store.get(p.id)
    assert got.total_votes == 2 and got.voter_count == 1


def test_close_and_claim_due(store):
    a = _make(store, closes_at=2000)
    b = _make(store)
    assert store.claim_due(now=1500) == []
    assert store.claim_due(now=2000) == [a.id]
    assert store.claim_due(now=2000) == []  # claimed exactly once
    assert store.toggle_vote(a.id, 0, "U1") is VoteOutcome.CLOSED
    # max-age closes polls without a deadline
    assert store.claim_due(now=10_000, max_age_seconds=5000) == [b.id]
    assert store.close(b.id) is False


def test_purge_and_delete(store):
    old = _make(store)
    store.toggle_vote(old.id, 0, "U1")
    store.close(old.id, now=2000)
    keep = _make(store)
    draft = Poll(question="d", options=[Option("x"), Option("y")], creator_id="U0", channel_id="C1")
    store.create_poll(draft, now=1000)  # never posted
    assert store.purge(closed_before=3000, abandoned_before=5000) == 2
    assert store.get(old.id) is None and store.get(draft.id) is None and store.get(keep.id)
    store.delete(keep.id)
    assert store.get(keep.id) is None


def test_concurrent_single_choice_votes(store):
    p = _make(store)
    errors = []

    def worker(i):
        try:
            for _ in range(5):
                store.toggle_vote(p.id, i % 3, "USAME")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(store.votes_by(p.id, "USAME")) <= 1  # never more than one vote in single-choice
