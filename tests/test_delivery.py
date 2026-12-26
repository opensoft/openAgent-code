from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import psycopg
import pytest
from conftest import ADMIN

from openagent.delivery import Delivery
from openagent.tower import Refusal


def test_precommit_fault_and_lost_receipt(rooms, chat, actors, clock):
    a = actors["alice"]
    with psycopg.connect(ADMIN) as db:
        db.execute("REVOKE INSERT ON rooms.outbox FROM oa_rooms")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            rooms.post(a, chat, "question", "same", "bot")
        assert not rooms.history(a, chat)["items"]
    finally:
        with psycopg.connect(ADMIN) as db:
            db.execute("GRANT INSERT ON rooms.outbox TO oa_rooms")
    with ThreadPoolExecutor(4) as pool:
        receipts = list(
            pool.map(lambda _: rooms.post(a, chat, "question", "same", "bot"), range(4))
        )
    assert receipts[0]["seq"] == 1
    assert all(row == receipts[0] for row in receipts)
    with rooms.db() as db:
        assert db.execute("SELECT count(*) n FROM rooms.outbox").fetchone()["n"] == 1
    with pytest.raises(Refusal, match="conflict"):
        rooms.post(a, chat, "different", "same", "bot")
    clock[0] += 3600
    with pytest.raises(Refusal, match="reconcile"):
        rooms.post(a, chat, "question", "same", "bot")
    assert rooms.receipt(a, chat, "same")["id"] == receipts[0]["id"]


def test_assignment_restart_and_takeover(rooms, delivery, actors, chat):
    a = actors["alice"]
    x, y = actors["session-1"], actors["session-2"]
    rooms.post(a, chat, "private", "q", "bot")
    for s in (x, y):
        rooms.tower.renew(s)
    assert delivery.poll(x) == delivery.poll(y) == []
    with pytest.raises(Refusal):
        rooms.choose(actors["bob"], chat, "bot", x.session)
    rooms.choose(a, chat, "bot", x.session)
    (event,) = delivery.poll(x)
    assert set(event) == {"event", "generation"}
    assert Delivery(rooms).poll(x) == [event]
    delivery.receive(x, **event, operation="delivered")
    assert delivery.receive(x, **event, operation="fetch")["body"] == "private"
    status = rooms.receipt(a, chat, "q")
    assert status["delivered"]
    assert status["acknowledged"] is None
    assert status["answer"] is None
    rooms.choose(a, chat, "bot", y.session)
    assert not delivery.poll(x)
    for op in ("delivered", "fetch", "ack", "answer"):
        with pytest.raises(Refusal):
            delivery.receive(x, **event, operation=op, body="bad", key="old")
    (second,) = delivery.poll(y)
    assert second["generation"] == event["generation"] + 1
    delivery.receive(y, **second, operation="ack")
    answer = delivery.receive(y, **second, operation="answer", body="ok", key="a")
    assert (
        delivery.receive(y, **second, operation="answer", body="ok", key="a") == answer
    )
    assert not delivery.poll(y)
    status = rooms.receipt(a, chat, "q")
    assert status["acknowledged"]
    assert status["answer"] == answer["id"]


def test_racing_answer_and_transfer(rooms, delivery, actors, chat):
    a, x, y = actors["alice"], actors["session-1"], actors["session-2"]
    rooms.tower.renew(x)
    rooms.post(a, chat, "request", "race", "bot")
    (event,) = delivery.poll(x)
    rooms.tower.renew(y)
    start = Barrier(3)

    def attempt(i):
        start.wait()
        if i == 0:
            return rooms.choose(a, chat, "bot", y.session)
        try:
            return delivery.receive(
                x, **event, operation="answer", body=str(i), key=str(i)
            )
        except Refusal:
            return None

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(attempt, range(3)))
    for remaining in delivery.poll(y):
        delivery.receive(y, **remaining, operation="answer", body="new", key="new")
    assert len(rooms.history(a, chat)["items"]) == 2
    assert rooms.receipt(a, chat, "race")["responder"] == "bot"


def test_offline_policy_and_expiry(rooms, delivery, actors, chat, clock):
    a, x = actors["alice"], actors["session-1"]
    rooms.post(a, chat, "please run a command", "q", "bot")
    clock[0] += 25
    rooms.tower.renew(x)
    (event,) = delivery.poll(x)
    for inactive in (
        replace(x, grant=""),
        replace(x, budget=0),
        replace(x, grant_until=0),
    ):
        with pytest.raises(Refusal):
            delivery.receive(
                inactive, **event, operation="answer", key="denied", body="no"
            )
    suspended = Delivery(rooms, lambda: False)
    with pytest.raises(Refusal):
        suspended.poll(x)
    assert Delivery(rooms).poll(x) == [event]
    clock[0] += 300
    assert rooms.receipt(a, chat, "q")["expired"]
    assert not delivery.poll(x)
    with pytest.raises(Refusal):
        delivery.receive(x, **event, operation="fetch")
    assert len(rooms.history(a, chat)["items"]) == 1


def test_revocation_after_wake(rooms, delivery, actors, chat):
    a, x = actors["alice"], actors["session-1"]
    rooms.tower.renew(x)
    rooms.post(a, chat, "private", "req", "bot")
    (event,) = delivery.poll(x)
    rooms.membership(a, chat, "revoke", "bot")
    with pytest.raises(Refusal):
        delivery.receive(x, **event, operation="fetch")
    with pytest.raises(Refusal):
        rooms.post(a, chat, "private", "req", "bot")


def test_mismatched_session_proof_fails_every_step(rooms, delivery, actors, chat):
    a, x = actors["alice"], actors["session-1"]
    rooms.tower.renew(x)
    rooms.post(a, chat, "private", "q", "bot")
    (event,) = delivery.poll(x)
    for stale in (
        replace(x, registration="other"),
        replace(x, runtime="other"),
        replace(x, device="other"),
    ):
        assert not delivery.poll(stale)
        for op in ("delivered", "ack", "fetch", "answer"):
            with pytest.raises(Refusal):
                delivery.receive(stale, **event, operation=op, body="bad", key="bad")
        with pytest.raises(Refusal):
            rooms.tower.withdraw(stale)
    assert delivery.receive(x, **event, operation="fetch")["body"] == "private"


def test_both_runtime_profiles_manual_exchange(rooms, delivery, actors):
    a = actors["alice"]
    for session in ("session-1", "session-3"):
        x = actors[session]
        rooms.tower.renew(x)
        r = rooms.create(a, "Chat", "direct", x.name)
        q = rooms.post(a, r, "Conversation only", "key", x.name)
        (event,) = delivery.poll(x)
        delivery.receive(x, **event, operation="delivered")
        assert delivery.receive(x, **event, operation="fetch")["id"] == q["id"]
        delivery.receive(
            x, **event, operation="answer", body="Synthetic response", key="a"
        )
        receipt = rooms.receipt(a, r, "key")
        assert receipt["responder"] == x.name
        assert receipt["acknowledged"] is None


def test_event_cursor_and_reply_grant_recheck(rooms, delivery, actors, chat):
    a, x = actors["alice"], actors["session-1"]
    rooms.tower.renew(x)
    for key in ("one", "two"):
        rooms.post(a, chat, key, key, "bot")
    first, second = delivery.poll(x)
    assert delivery.poll(x, after=first["event"]) == [second]
    assert not delivery.poll(x, after=second["event"])
    delivery.receive(x, **first, operation="answer", body="ok", key="one-answer")
    with pytest.raises(Refusal):
        delivery.receive(
            replace(x, grant=""),
            **first,
            operation="answer",
            body="ok",
            key="one-answer",
        )
