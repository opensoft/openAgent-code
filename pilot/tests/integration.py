"""Real local service and database. Three adapter processes and no model traffic."""

import json
import sys
import time
from itertools import permutations
from uuid import uuid4

import httpx
import psycopg
from lab import AGENTS, API, LAB, ORIGIN, SERVICE, project, publish, put, stamp
from openagent_pilot.service import dsn, ready
from protocol_peers import Peer

from openagent.tower import Tower


def main(db, human):
    plan = json.loads((SERVICE / "plan.json").read_text())
    keys = json.loads((LAB / "keys.json").read_text())
    human.headers["Authorization"] = "Bearer " + keys["human"]
    intents = {}
    general = None
    peers = []

    def refresh(enabled=True):
        publish(plan, keys, intents, general, enabled)

    def until(check, timeout=30, active=True):
        limit = time.monotonic() + timeout
        next_refresh = 0
        while time.monotonic() < limit:
            if active and time.monotonic() >= next_refresh:
                refresh()
                next_refresh = time.monotonic() + 2
            if active:
                for peer in peers:
                    assert peer.error is None, (peer.name, peer.error)
                    if peer.process.poll() is not None:
                        raise AssertionError(f"adapter held unexpectedly: {peer.name}")
            if result := check():
                return result
            time.sleep(0.15)
        raise AssertionError(f"timeout waiting at line {check.__code__.co_firstlineno}")

    def live():
        try:
            return human.get("/health/live").status_code == 200
        except httpx.ConnectError:
            return False

    def sql(query, args=()):
        return db.execute(query, args).fetchall()

    def post(path, **body):
        return human.post("/api/rooms" + path, json=body).raise_for_status().json()

    def human_exchange(room, name):
        key = uuid4().hex
        path = "/" + room + "/messages"
        question = {"recipient": name, "key": key, "body": "pilot-" + key}
        first = post(path, **question)
        assert post(path, **question)["id"] == first["id"]

        def receipt():
            r = human.get(f"/api/rooms/{room}/receipt/{key}").raise_for_status().json()
            return r if r["answer"] else None

        answer = until(receipt)
        assert (
            answer["responder"] == name
            and answer["acknowledged"]
            and answer["delivered"]
        )
        assert sql(
            "SELECT body FROM rooms.message WHERE id=%s AND parent=%s",
            (answer["answer"], first["id"]),
        ) == [("received-" + key,)]

    until(live, 15, False)
    tower = Tower(dsn(SERVICE, "tower"), time.time)
    rooms = Tower(dsn(SERVICE, "rooms"), time.time)
    assert ready(tower, rooms) and not ready(rooms, tower)
    print("PASS database role separation")
    assert human.get("/health/ready").status_code == 503
    assert (
        human.post(
            "/api/rooms", json={"kind": "general", "title": "General"}
        ).status_code
        == 503
    )
    refresh()
    assert human.get("/health/ready").status_code == 200
    alpha = stamp(plan, plan["members"][1]) + "."
    for ticket in (keys["alpha"], alpha + keys["gamma"], alpha + keys["human"]):
        assert (
            human.post(
                "/api/tower/renew", headers={"Authorization": "Bearer " + ticket}
            ).status_code
            == 401
        )
    print("PASS startup hold, enabled readiness and mismatched bindings")
    general = post("", title="General", kind="general")["room"]
    assert (
        human.post(
            f"/api/rooms/{general}/messages",
            json={"body": "unapproved", "key": uuid4().hex},
        ).status_code
        == 404
    )
    try:
        refresh()
        if sys.argv[1:] == ["interrupt"]:
            peer = Peer("gamma")
            peers.append(peer)
            until(peer.started.is_set)
            until(
                lambda: (
                    "gamma"
                    in human.get(f"/api/rooms/{general}/members")
                    .raise_for_status()
                    .json()["members"]
                )
            )
            key = uuid4().hex
            path = f"/{general}/messages"
            post(path, recipient="gamma", key=key, body="pilot-" + key)
            until(peer.slow.is_set)
            # A second question cannot bypass the single-flight limit.
            extra = uuid4().hex
            assert (
                human.post(
                    "/api/rooms" + path,
                    json={"recipient": "gamma", "key": extra, "body": "pilot-" + extra},
                ).status_code
                == 409
            )
            # Withdraw server-side only. The adapter still has an apparently valid permit.
            state = project(plan, keys)
            state["participants"][-1]["consent"] = False
            put(SERVICE / "projection.json", state)
            assert human.get("/health/ready").status_code == 503
            until(lambda: peer.process.poll() == 1, 10, False)
            assert peer.prompt_count == 1
            assert sql("SELECT kind,acknowledged FROM rooms.message") == [
                ("question", None)
            ]
            assert sql("SELECT completed FROM rooms.outbox") == [(False,)]
            refresh()
            retry = Peer("gamma")
            peers.append(retry)
            until(lambda: retry.process.poll() == 1, 10, False)
            assert not retry.started.is_set() and retry.prompt_count == 0
            refresh(False)
            print(
                "PASS overlap refused, consent withdrawn mid-turn, no answer or acknowledgement, uncertain restart stopped before runtime"
            )
            return

        for name in AGENTS:
            peers.append(Peer(name))
            until(peers[-1].started.is_set)
        until(
            lambda: (
                len(
                    human.get(f"/api/rooms/{general}/members")
                    .raise_for_status()
                    .json()["members"]
                )
                == 4
            )
        )
        print("PASS registered participants and explicit General membership")
        deadline = time.monotonic() + 60
        until(lambda: time.monotonic() >= deadline, 70)
        assert all(peer.prompt_count == 0 for peer in peers)
        assert sql(
            "SELECT count(*) FROM tower.presence WHERE NOT withdrawn AND until_at>%s",
            (int(time.time()),),
        ) == [(3,)]
        print("PASS 60s idle interval with three continuously renewable bindings")

        def denied_question(key):
            return (
                human.post(
                    "/api/rooms/ask",
                    headers={"Authorization": "Bearer " + alpha + keys["alpha"]},
                    json={"recipient": "beta", "key": key, "body": "pilot-" + key},
                ).status_code
                == 404
            )

        assert denied_question(uuid4().hex)
        assert not sql("SELECT spent FROM rooms.initiation_budget")
        for name in AGENTS:
            direct = post("", title="Direct", kind="direct", peer=name)["room"]
            human_exchange(direct, name)
        assert peers[-1].slow.is_set()
        print("PASS 3 human direct round trips including a 16s turn across 14s proofs")
        for sender, target in permutations(AGENTS, 2):
            key = uuid4().hex
            intents[sender] = {"peer": target, "key": key}

            def confirmed(sender=sender, key=key):
                return sql(
                    "SELECT 1 FROM rooms.initiation WHERE author=%s AND retry_key=%s AND confirmed IS NOT NULL",
                    (sender, key),
                )

            until(confirmed)
            del intents[sender]
            refresh()
        print("PASS 6 independent directed agent questions, answers and confirmations")
        for name in AGENTS:
            human_exchange(general, name)
        assert [p.prompt_count for p in peers] == [6, 6, 6]
        assert sql(
            "SELECT kind,count(*) FROM rooms.message GROUP BY kind ORDER BY kind"
        ) == [("answer", 12), ("question", 12)]
        assert sql("SELECT count(*) FROM rooms.outbox WHERE completed") == [(12,)]
        assert sql("SELECT spent FROM rooms.reply_budget") == [(4,)] * 3
        assert sql("SELECT spent FROM rooms.initiation_budget") == [(2,)] * 3
        key = uuid4().hex
        # Enable the server decision only to isolate enforcement of its initiation cap.

        state = project(plan, keys)
        state["participants"][1]["initiate"] = {"peer": "beta", "key": key}
        put(SERVICE / "projection.json", state)
        assert denied_question(key)
        print(
            "PASS 3 General exchanges, human retries, 12 completed deliveries and separate budgets"
        )
        refresh(False)
        assert live() and human.get("/health/ready").status_code == 503
        assert human.post("/api/rooms", json={}).status_code == 503
        until(lambda: all(p.process.poll() == 1 for p in peers), 10, False)
        print("PASS hold stops all adapters and API traffic with liveness preserved")
    finally:
        for peer in peers:
            peer.close()


if __name__ == "__main__":
    with (
        psycopg.connect(
            "dbname=openagent_test user=postgres host=127.0.0.1", autocommit=True
        ) as db,
        httpx.Client(base_url=ORIGIN, headers=API, trust_env=False) as client,
    ):
        main(db, client)
