from dataclasses import replace
from uuid import uuid4

import pytest

from openagent.integrations import Approval, Handoffs
from openagent.tower import Refusal


def test_community_and_branch(rooms, actors):
    a, b, red = actors["alice"], actors["bob"], actors["red"]
    general = rooms.create(a, "General", "general")
    rooms.create(red, "General", "general")
    assert rooms.list_rooms(red)[0]["id"] != general
    with pytest.raises(Refusal):
        rooms.membership(red, general, "join")
    rooms.membership(b, general, "join")
    branch = rooms.create(a, "Private", "private", parent=general)
    old = rooms.post(a, branch, "Before admission", "one")
    assert [r["id"] for r in rooms.list_rooms(b)] == [general]
    rooms.membership(a, branch, "invite", "bob")
    with pytest.raises(Refusal):
        rooms.history(b, branch)
    rooms.membership(b, branch, "decline")
    assert [r["id"] for r in rooms.list_rooms(b)] == [general]
    rooms.membership(a, branch, "invite", "bob")
    rooms.membership(b, branch, "accept")
    assert not rooms.history(b, branch)["items"]
    with pytest.raises(Refusal):
        rooms.post(b, branch, "Reply to hidden item", "bad", parent=old["id"])
    msg = rooms.post(a, branch, "visible", "two")
    reply = rooms.post(b, branch, "noted", "three", parent=msg["id"])
    first = rooms.history(b, branch, limit=1)
    assert first["items"][0]["id"] == msg["id"]
    assert rooms.history(b, branch, first["next"])["items"][0]["id"] == reply["id"]
    assert len(rooms.history(b, branch, query="VISIBLE")["items"]) == 1
    rooms.membership(a, branch, "revoke", "bob")
    for op in (
        lambda: rooms.history(b, branch, first["next"]),
        lambda: rooms.receipt(b, branch, "three"),
        lambda: rooms.history(b, branch, query="visible"),
    ):
        with pytest.raises(Refusal, match="unavailable"):
            op()


def test_expired_invitation_and_archive(rooms, actors, clock):
    a, b = actors["alice"], actors["bob"]
    r = rooms.create(a, "Private", "private")
    rooms.membership(a, r, "invite", "bob")
    clock[0] += 301
    assert not rooms.list_rooms(b)
    with pytest.raises(Refusal):
        rooms.membership(b, r, "accept")
    rooms.membership(a, r, "invite", "bob")
    rooms.membership(b, r, "accept")
    rooms.post(a, r, "one", "first")
    rooms.membership(a, r, "archive")
    with pytest.raises(Refusal):
        rooms.post(b, r, "two", "second")
    assert len(rooms.history(b, r)["items"]) == 1
    rooms.membership(b, r, "leave")
    with pytest.raises(Refusal):
        rooms.history(b, r)


def test_resynchronization_after_retention(rooms, actors, chat):
    a = actors["alice"]
    first = rooms.post(a, chat, "one", "first")
    second = rooms.post(a, chat, "two", "second")
    rooms.confirm(a, chat, second["id"])
    rooms.confirm(a, chat, first["id"])
    with rooms.db() as db:
        assert (
            db.execute(
                "SELECT cursor FROM rooms.member WHERE principal='alice'"
            ).fetchone()["cursor"]
            == 2
        )
        db.execute("UPDATE rooms.room SET floor=1 WHERE id=%s", (chat,))
    with pytest.raises(Refusal, match="resync"):
        rooms.history(a, chat, first["id"])
    assert [r["id"] for r in rooms.history(a, chat)["items"]] == [second["id"]]
    with pytest.raises(Refusal):
        rooms.receipt(a, chat, "first")


def test_summary_replay_and_suspension(rooms, actors, clock):
    a = actors["alice"]
    private = rooms.create(a, "Secret", "private")
    general = rooms.create(a, "General", "general")
    rooms.post(a, private, "Secret material", "one")
    grant = Approval("blue", private, "v1", "shared", "Ready", 200, uuid4())

    class Board:
        def __init__(self):
            self.published = {}
            self.lost = True

        def publish_once(self, key, destination, text):
            self.published.setdefault(key, (destination, text))
            if self.lost:
                self.lost = False
                raise TimeoutError
            return "receipt"

    board = Board()
    enabled = [True]
    bridge = Handoffs(rooms, board, lambda *_: grant, lambda: enabled[0])
    assert bridge.lane(a, general) == {"conversation": general}
    with pytest.raises(Refusal):
        bridge.lane(a, private)
    for target, text in (("other", "Ready"), ("shared", "Secret material")):
        with pytest.raises(Refusal):
            bridge.publish(a, private, "v1", target, text)
    with pytest.raises(TimeoutError):
        bridge.publish(a, private, "v1", "shared", "Ready")
    for _ in range(2):
        assert bridge.publish(a, private, "v1", "shared", "Ready") == "receipt"
    assert list(board.published) == [grant.publication_id.hex]
    assert private not in repr(board.published)
    assert list(board.published.values()) == [("shared", "Ready")]
    enabled[0] = False
    with pytest.raises(Refusal):
        bridge.publish(a, private, "v1", "shared", "Ready")
    assert rooms.history(a, private)["items"][0]["body"] == "Secret material"


def test_budget_no_self_or_reply_loop(rooms, actors, chat, delivery):
    a = actors["alice"]
    x = replace(actors["session-1"], budget=1)
    rooms.tower.renew(x)
    rooms.post(a, chat, "please launch something", "first", "bot")
    (event,) = delivery.poll(x)
    delivery.receive(x, **event, operation="answer", key="a1", body="Conversation only")
    assert delivery.poll(x) == []
    with pytest.raises(Refusal):
        rooms.post(x, chat, "loop", "new", "bot")
    rooms.post(a, chat, "second", "q2", "bot")
    (event,) = delivery.poll(x)
    with pytest.raises(Refusal):
        delivery.receive(x, **event, operation="answer", key="a2", body="No")
    assert rooms.receipt(a, chat, "q2")["answer"] is None


def test_rejoining_does_not_replay_old_retry_receipt(rooms, actors):
    a, b = actors["alice"], actors["bob"]
    room = rooms.create(a, "Join", "open")
    rooms.membership(b, room, "join")
    rooms.post(b, room, "previous membership", "old")
    rooms.membership(b, room, "leave")
    rooms.membership(b, room, "join")
    assert rooms.history(b, room)["items"] == []
    with pytest.raises(Refusal):
        rooms.post(b, room, "previous membership", "old")
