from dataclasses import replace

import psycopg
import pytest
from conftest import ADMIN, ROOMS, SCHEMA, TOWER

from openagent.tower import Refusal, discover


def test_real_tower_registry_filters_candidates(local_tower, actors):
    socket, allowed = local_tower
    assert sorted(actors) == [
        "alice",
        "bob",
        "red",
        "session-1",
        "session-2",
        "session-3",
    ]
    assert not discover(socket, {})
    assert not discover(
        socket, {k: replace(a, registration="different") for k, a in allowed.items()}
    )


def test_roles_and_migration(tower, actors):
    tower.renew(actors["session-1"])
    with psycopg.connect(ADMIN) as db:
        db.execute(SCHEMA.read_text())
    assert len(tower.candidates("blue", "bot")) == 1
    for dsn, table in [(ROOMS, "tower.presence"), (TOWER, "rooms.message")]:
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            psycopg.connect(dsn) as db,
        ):
            db.execute(f"DELETE FROM {table}")
    assert tower.candidates("red", "bot") == []


def test_binding_lifecycle(tower, actors, clock):
    first = actors["session-1"]
    tower.renew(first)
    with pytest.raises(Refusal):
        tower.renew(replace(first, device="wrong"))
    tower.withdraw(first)
    with pytest.raises(Refusal):
        tower.renew(first)
    second = actors["session-2"]
    tower.renew(second)
    clock[0] += 60
    assert tower.candidates("blue", "bot") == []
    with pytest.raises(Refusal):
        tower.renew(second)
