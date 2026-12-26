"""Exercises two sides of a pg_dump/pg_restore in the disposable test namespace."""

import os
import sys
from dataclasses import replace

import psycopg

from openagent.delivery import Delivery
from openagent.recovery import reconcile
from openagent.rooms import Rooms
from openagent.tower import Actor, Refusal, Tower

if os.environ.get("OPENAGENT_TEST_ISOLATED") != "1":
    raise SystemExit("Use tests/run.sh")
mode = sys.argv[1]
database = {"seed": "oa_snapshot", "restore": "oa_restored"}[mode]
ds = "host=127.0.0.1 dbname=" + database + " user="


def clock():
    return 200


admin = ds + "postgres"
tower = Tower(ds + "oa_tower", clock)
rooms = Rooms(
    ds + "oa_rooms",
    tower,
    {"test": {"human": "human", "bot": "agent", "former": "human"}},
)
relay = Delivery(rooms)
a = Actor("test", "human", operator=True)
former = Actor("test", "former")
old = Actor(
    "test", "bot", "old-session", "device", "codex", "fixture", 900, "scoped", 3, 800
)


def refused(action):
    try:
        action()
    except Refusal:
        return
    raise AssertionError("operation unexpectedly permitted")


if mode == "seed":
    with psycopg.connect(admin) as db, open("src/openagent/schema.sql") as f:
        db.execute(f.read())
    tower.renew(old)
    room = rooms.create(a, "Restore", "direct", "bot")
    other = rooms.create(a, "Project", "private")
    rooms.membership(a, other, "invite", "former")
    rooms.membership(former, other, "accept")
    retained = rooms.create(former, "Retained", "private")
    rooms.membership(former, retained, "invite", a.name)
    rooms.membership(a, retained, "accept")
    for key in ("complete", "pending"):
        rooms.post(a, room, "Question", key, "bot")
        (event,) = relay.poll(old)
        relay.receive(old, **event, operation="delivered")
        if key == "complete":
            relay.receive(old, **event, operation="answer", body="One", key="first")
else:

    def recover(allowed):
        with psycopg.connect(admin) as db:
            reconcile(db, lambda s, r, p: p != "former", lambda e, m: allowed)

    refused(lambda: recover(False))
    recover(True)
    assert not rooms.list_rooms(former)
    retained = next(r["id"] for r in rooms.list_rooms(a) if r["title"] == "Retained")
    refused(lambda: rooms.membership(former, retained, "invite", "bot"))
    refused(lambda: rooms.membership(former, retained, "revoke", a.name))
    refused(lambda: rooms.membership(former, retained, "archive"))
    assert rooms.members(a, retained) == {"owner": False, "members": [a.name]}
    rooms.post(a, retained, "Membership retained", "confirmed")
    refused(lambda: tower.renew(old))
    fresh = replace(old, session="fresh", registration="new")
    tower.renew(fresh)
    (event,) = relay.poll(fresh)
    assert event["generation"] == 2
    refused(lambda: relay.receive(old, event["event"], 1, "fetch"))
    message = relay.receive(fresh, **event, operation="fetch")
    room = message["room_id"]
    assert rooms.receipt(a, room, "pending")["id"] == message["id"]
    assert rooms.receipt(a, room, "complete")["answer"]
    relay.receive(fresh, **event, operation="answer", body="Two", key="second")
    assert not relay.poll(fresh)
    assert len(rooms.history(a, room)["items"]) == 4
    print(
        "Recovery passed. One completed answer preserved, one pending event reconciled, stale access refused."
    )
