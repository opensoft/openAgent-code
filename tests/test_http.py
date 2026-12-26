import subprocess
from select import select

import httpx

from openagent.client import Receiver


def test_independent_browser_exchange(server):
    receiver = Receiver(server, "session-1")
    receiver.renew()
    competitor = Receiver(server, "session-2")
    competitor.renew()
    with subprocess.Popen(
        ["node", "tests/browser.cjs", server],
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            assert select([proc.stdout], [], [], 15)[0]
            assert proc.stdout.readline().strip() == "pending"
            assert competitor.poll() == []
            (event,) = receiver.poll()
            question = receiver.receive(event)
            assert question["author"] == "alice"
            assert question["body"] == "Which test is due? <b>literal</b>"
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
            competitor.close()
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
            assert resp.status_code == 404
            assert resp.json() == {"error": "unavailable"}
