"""Validate a populated pre-MVP ledger against the additive installation."""

import os
from hashlib import sha256

import psycopg
import pytest
from conftest import ADMIN, ROOMS, SCHEMA, TOWER

from openagent.delivery import Delivery
from openagent.rooms import Rooms
from openagent.tower import Tower


def test_upgrade_preserves_pending_question(actors, clock):
    if os.environ.get("OPENAGENT_TEST_ISOLATED") != "1":
        pytest.fail("Disposable test database required")

    def legacy(dsn):
        return dsn.replace("openagent_test", "oa_upgrade")

    with psycopg.connect(ADMIN, autocommit=True) as db:
        db.execute("CREATE DATABASE oa_upgrade")
    migration = SCHEMA.read_text()
    original = migration.split("\n-- Feature 002.", 1)[0]
    # Exact schema from Feature 001, including its trailing newline.
    assert (
        sha256(original.encode()).hexdigest()
        == "374cec8fd495d57986c36f251cd3403208840c408d7a6ba52b36ba72b7d918a7"
    )
    with psycopg.connect(legacy(ADMIN)) as db:
        db.execute(original)
    tower = Tower(legacy(TOWER), lambda: clock[0])
    rooms = Rooms(legacy(ROOMS), tower, {"blue": {"alice": "human", "bot": "agent"}})
    a, receiver = actors["alice"], actors["session-1"]
    room = rooms.create(a, "Legacy", "direct", "bot")
    question = rooms.post(a, room, "Before upgrade", "existing", "bot")
    tower.renew(receiver)
    with psycopg.connect(legacy(ADMIN)) as db:
        db.execute(migration)
        db.execute(migration)
    assert rooms.post(a, room, "Before upgrade", "existing", "bot") == question
    relay = Delivery(rooms)
    (event,) = relay.poll(receiver)
    fetched = relay.receive(receiver, **event, operation="fetch")
    assert fetched["id"] == question["id"]
    assert fetched["body"] == "Before upgrade"
