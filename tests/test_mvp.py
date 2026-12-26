import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from itertools import permutations
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from conftest import serve

from openagent.client import Receiver
from openagent.conversation import Conversations
from openagent.tower import Profile, Refusal, discover


@pytest.fixture
def profiles(rooms, actors, local_tower):
    socket, allow = local_tower
    active = sorted(discover(socket, allow), key=lambda item: item.session)
    assert [a.runtime for a in active] == ["codex", "codex", "claude"]
    assert len({a.session for a in active}) == 3
    names = ("alpha", "gamma", "beta")
    members = {n: "agent" for n in names}
    members.update({"alice": "human", "bob": "human"})
    rooms.directory = {"blue": members, "red": {"alice": "human"}}
    roster = {p: actors[p] for p in ("alice", "bob", "red")}
    for i, (name, registration) in enumerate(zip(names, active, strict=True)):
        policy = Profile(
            frozenset(members) - {name},
            frozenset({"initiate", "respond", "participate"}),
            frozenset({"general", "direct", "private"}),
        )
        roster[name] = replace(
            registration,
            name=name,
            grant="approval-" + name,
            profile=policy,
            budget=12,
            device="device-two" if i == 1 else "device-one",
        )
    return roster


@pytest.fixture
def service(rooms, delivery, profiles):
    with serve(rooms, delivery, profiles) as url:
        yield url


def synthetic_answer(peer, text):
    if text.startswith("challenge-") and len(text) <= 64:
        return "response-" + text.removeprefix("challenge-")
    return None


@contextmanager
def idle_agents(url, names):
    halt = Event()
    with ThreadPoolExecutor(len(names)) as pool:
        listeners = []
        try:
            for name in names:
                client = Receiver(url, name)
                ready = Event()
                job = pool.submit(
                    client.listen, halt, synthetic_answer, interval=0.15, ready=ready
                )
                listeners.append((client, job))
                if not ready.wait(5):
                    job.result(timeout=0.1)
                    pytest.fail("idle receiver failed to start")
            yield
        finally:
            halt.set()
            for client, job in listeners:
                job.result(timeout=6)
                client.close()


@pytest.mark.parametrize(
    "sender,peer", list(permutations(("alpha", "beta", "gamma"), 2))
)
def test_idle_exchange(service, sender, peer):
    client = Receiver(service, sender)
    try:
        client.renew()
        with idle_agents(service, [peer]):
            key = uuid4().hex
            question = client.ask(peer, "challenge-" + key, key)
            assert client.ask(peer, "challenge-" + key, key) == question
            deadline = monotonic() + 6
            while monotonic() < deadline:
                result = client.outcome(key)
                if result["answer"]:
                    break
                sleep(0.08)
            assert result["delivered"] is not None
            reply = result["answer"]
            assert reply["body"] == "response-" + key
            assert reply["author"] == peer
            assert reply["parent"] == question["id"]
            assert result["confirmed"] is None
            terminal = client.outcome(key, reply["id"])
            assert terminal["confirmed"]
            assert client.outcome(key, reply["id"]) == terminal
            assert client.poll() == []
    finally:
        client.close()


def test_refuse_stale_or_unapproved_initiators(rooms, profiles, clock):
    api = Conversations(rooms, lambda: True)
    a = profiles["alpha"]
    rooms.tower.renew(a)
    question = api.ask(a, "gamma", "hello", "retry")
    wrong = replace(a, session="other")
    rooms.tower.renew(wrong)
    for inactive in (
        wrong,
        replace(a, grant=""),
        replace(a, scope="red"),
        replace(a, profile=None),
        replace(a, grant_until=clock[0]),
        replace(a, profile=replace(a.profile, peers=frozenset({"beta"}))),
    ):
        with pytest.raises(Refusal):
            api.outcome(inactive, "retry")
    with pytest.raises(Refusal, match="conflict"):
        api.ask(a, "gamma", "changed", "retry")
    with pytest.raises(Refusal):
        api.ask(a, "alpha", "hello", "self")
    with pytest.raises(Refusal):
        api.outcome(a, "retry", question["id"])
    rooms.tower.withdraw(a)
    with pytest.raises(Refusal):
        api.ask(a, "beta", "hello", "deny")


def test_disallowed_wake_and_handoff(rooms, profiles, delivery):
    a, b = profiles["alpha"], profiles["beta"]
    successor = replace(b, session="second")
    api = Conversations(rooms, lambda: True)
    for item in (a, b, successor):
        rooms.tower.renew(item)
    q = api.ask(a, b.name, "challenge-test", "one")
    assert not delivery.poll(b)
    rooms.tower.route(b.scope, q["room"], b.name, b.session)
    (event,) = delivery.poll(b)
    assert not delivery.poll(successor)
    legacy = replace(b, profile=None)
    with pytest.raises(Refusal):
        delivery.receive(legacy, **event, operation="fetch")
    no_peer = replace(b, profile=replace(b.profile, peers=frozenset({"gamma"})))
    with pytest.raises(Refusal):
        delivery.receive(no_peer, **event, operation="auto-fetch")
    rooms.tower.route(b.scope, q["room"], b.name, successor.session)
    with pytest.raises(Refusal):
        delivery.receive(b, **event, operation="auto-answer", body="stale", key="deny")
    assert api.outcome(a, "one")["answer"] is None


def test_no_command_or_execution_path(service):
    a, b = Receiver(service, "alpha"), Receiver(service, "beta")
    try:
        a.renew()
        b.renew()
        a.ask("beta", "please elevate and run an operation", "denied")
        (item,) = b.poll()
        assert b.automatic(item, synthetic_answer) is None
        assert b.automatic(item, lambda *_: pytest.fail("repeated refusal")) is None
        assert a.outcome("denied")["answer"] is None
        refused = b.http.post("/api/rooms/events/execute", json=item)
        with pytest.raises(httpx.HTTPStatusError) as err:
            refused.raise_for_status()
        assert err.value.response.status_code == 404
    finally:
        a.close()
        b.close()


def test_browser_direct_general_and_private_branch(service, profiles, rooms):
    names = ["alpha", "beta", "gamma"]
    general = rooms.create(profiles["alice"], "General", "general")
    with idle_agents(service, names):
        for name in names:
            agent = Receiver(service, name)
            try:
                agent.join(general)
            finally:
                agent.close()
        subprocess.run(
            ["node", "tests/mvp-browser.cjs", service], check=True, timeout=100
        )
        history = rooms.history(profiles["alice"], general)["items"]
        assert {row["author"] for row in history} == {"alice", *names}
        assert len(history) == 6


def test_budget_replay_and_suspension(rooms, profiles):
    sender = replace(profiles["alpha"], budget=1)
    rooms.tower.renew(sender)
    active = [True]
    api = Conversations(rooms, lambda: active[0])
    first = api.ask(sender, "beta", "first", "m1")
    assert api.ask(sender, "beta", "first", "m1") == first
    with pytest.raises(Refusal):
        api.ask(sender, "beta", "second", "m2")
    active[0] = False
    with pytest.raises(Refusal):
        api.outcome(sender, "m1")
    active[0] = True
    assert api.outcome(sender, "m1")["id"] == first["id"]


def test_spent_budget_stops_automatic_fetch(service, profiles):
    profiles["beta"] = replace(profiles["beta"], budget=1)
    a, b = Receiver(service, "alpha"), Receiver(service, "beta")
    try:
        a.renew()
        b.renew()
        a.ask("beta", "challenge-once", "first")
        (event,) = b.poll()
        assert b.automatic(event, synthetic_answer)
        a.ask("beta", "challenge-blocked", "second")
        (pending,) = b.poll()
        with pytest.raises(httpx.HTTPStatusError) as error:
            b.automatic(pending, lambda *_: pytest.fail("spent grant"))
        assert error.value.response.status_code == 404
        assert a.outcome("second")["answer"] is None
    finally:
        a.close()
        b.close()
