import os
import socket
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
import uvicorn
from agenttower.agents.mutex import AgentLockMap, RegisterLockMap
from agenttower.agents.service import AgentService
from agenttower.socket_api.methods import DaemonContext
from agenttower.socket_api.server import ControlServer, serve_forever_in_thread
from agenttower.state.agents import insert_agent
from agenttower.state.schema import CURRENT_SCHEMA_VERSION, open_registry

from openagent.api import create_app
from openagent.delivery import Delivery
from openagent.rooms import Rooms
from openagent.tower import Actor, Tower, discover

DSN = "host=127.0.0.1 dbname=openagent_test connect_timeout=3 user="
ADMIN = DSN + "postgres"
ROOMS = DSN + "oa_rooms"
TOWER = DSN + "oa_tower"
SCHEMA = Path(__file__).parents[1] / "src/openagent/schema.sql"
STAMP = "2030-01-01T00:00:00Z"


@pytest.fixture(scope="session")
def local_tower(tmp_path_factory):
    root = tmp_path_factory.mktemp("isolated")
    db = root / "state.sqlite"
    socket = root / "test.sock"
    conn, _ = open_registry(db)
    allowed = {}
    for i, runtime in enumerate(
        ("codex", "codex", "claude", "codex", "claude"), start=1
    ):
        key = f"agt_{i:012x}"
        insert_agent(
            conn,
            agent_id=key,
            pane_key=("fixture", "local", "test", 0, i, f"%{i}"),
            role="unknown",
            capability=runtime,
            label="Synthetic",
            project_path="/project",
            parent_agent_id=None,
            effective_permissions_json="{}",
            created_at=STAMP,
            last_registered_at=STAMP,
            active=i != 5,
        )
        if i != 4:
            allowed[key] = Actor(
                "blue",
                "bot" if i < 3 else "other",
                f"session-{i}",
                "sandbox",
                runtime,
                STAMP,
                5000,
                "test-policy",
                5,
                3000,
            )
    conn.close()
    service = AgentService(
        lambda: sqlite3.connect(db),
        RegisterLockMap(),
        AgentLockMap(),
        None,
        CURRENT_SCHEMA_VERSION,
    )
    context = DaemonContext(
        os.getpid(), datetime.now(UTC), socket, db, "test", agent_service=service
    )
    server = ControlServer(socket, context)
    thread = serve_forever_in_thread(server)
    try:
        yield socket, allowed
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


@pytest.fixture(scope="session")
def actors(local_tower):
    agents = discover(*local_tower)
    assert len(agents) == 3
    return dict(
        alice=Actor("blue", "alice", operator=True),
        bob=Actor("blue", "bob"),
        red=Actor("red", "alice", operator=True),
        **{a.session: a for a in agents},
    )


@pytest.fixture
def clock():
    return [100]


@pytest.fixture
def tower(clock):
    if os.environ.get("OPENAGENT_TEST_ISOLATED") != "1":
        pytest.fail("Use tests/run.sh with a disposable database")
    with psycopg.connect(ADMIN) as db:
        db.execute(SCHEMA.read_text())
        db.execute("""TRUNCATE rooms.initiation,rooms.initiation_budget,tower.assignment,tower.presence,rooms.publication,rooms.reply_budget,
             rooms.delivery,rooms.outbox,rooms.message,rooms.member,rooms.room""")
    return Tower(TOWER, lambda: clock[0])


@pytest.fixture
def rooms(tower):
    return Rooms(
        ROOMS,
        tower,
        {
            "blue": {
                "alice": "human",
                "bob": "human",
                "bot": "agent",
                "other": "agent",
            },
            "red": {"alice": "human", "bot": "agent"},
        },
    )


@pytest.fixture
def delivery(rooms):
    return Delivery(rooms)


@pytest.fixture
def chat(rooms, actors):
    return rooms.create(actors["alice"], "Question", "direct", "bot")


@contextmanager
def serve(rooms, delivery, actors):
    app = create_app(rooms, delivery, actors.get)
    # asyncio disables Nagle only for an explicit TCP protocol number.
    with socket.socket(proto=socket.IPPROTO_TCP) as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(
            app, access_log=False, log_level="error", lifespan="off"
        )
        instance = uvicorn.Server(config)
        thread = threading.Thread(
            target=instance.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if instance.started:
                    break
                time.sleep(0.02)
            assert instance.started
            yield "http://127.0.0.1:" + str(sock.getsockname()[1])
        finally:
            instance.should_exit = True
            thread.join(3)


@pytest.fixture
def server(rooms, delivery, actors):
    with serve(rooms, delivery, actors) as url:
        yield url
