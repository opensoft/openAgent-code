import socket
import subprocess
import threading
import time
from select import select

import httpx
import pytest
import uvicorn

from openagent.api import create_app
from openagent.client import Receiver


@pytest.fixture
def server(rooms, delivery, actors):
    app = create_app(rooms, delivery, actors.get)
    with socket.socket() as sock:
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


def test_independent_browser_exchange(server):
    receiver = Receiver(server, "session-1")
    receiver.renew()
    with subprocess.Popen(
        ["node", "tests/browser.cjs", server],
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            assert select([proc.stdout], [], [], 15)[0]
            assert proc.stdout.readline().strip() == "pending"
            (event,) = receiver.poll()
            question = receiver.receive(event)
            assert (
                question["author"] == "alice"
                and question["body"] == "Which test is due? <b>literal</b>"
            )
            print("next", file=proc.stdin, flush=True)
            assert select([proc.stdout], [], [], 15)[0]
            assert proc.stdout.readline().strip() == "Accepted · Delivered"
            receiver.acknowledge(event)
            answer = receiver.answer(event, "Synthetic answer")
            assert answer["parent"] == question["id"]
            stdout, _ = proc.communicate("next\n", timeout=15)
            assert "Acknowledged · Answered" in stdout
            assert proc.returncode == 0
            assert not receiver.poll()
            receiver.withdraw()
        finally:
            receiver.close()
            if proc.poll() is None:
                proc.kill()


def test_interface_gates(server, rooms, actors):
    with httpx.Client(base_url=server, trust_env=False) as c:
        room = {"title": "hidden", "kind": "private"}
        c.headers.update({"x-api-major": "1", "x-authorization-profile": "bound-v1"})
        assert c.post("/api/rooms", json=room).status_code == 401
        c.headers["Authorization"] = "Bearer alice"
        for bad in (
            {"x-api-major": "3"},
            {"x-authorization-profile": "unknown"},
            {"x-require": "launch"},
        ):
            assert c.post("/api/rooms", json=room, headers=bad).status_code == 409
        assert c.post("/api/rooms", json={**room, "operator": True}).status_code == 422
        assert not rooms.list_rooms(actors["alice"])
        assert (
            c.get("/api/tower/discover", headers={"x-require": "discover"}).status_code
            == 200
        )
        rid = c.post("/api/rooms", json=room).json()["room"]
        c.headers["Authorization"] = "Bearer red"
        assert not c.get("/api/rooms").json()
        for resource in (rid, "missing"):
            resp = c.get(f"/api/rooms/{resource}/messages")
            assert resp.status_code == 404 and resp.json() == {"error": "unavailable"}
