"""Each component refuses unsupported semantics before any write or disclosure."""

from dataclasses import replace
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from conftest import ADMIN, serve
from fastapi.routing import APIRoute

from openagent.api import INTERFACES, create_app
from openagent.client import Receiver
from openagent.rooms import NOTICE, RETRY
from openagent.tower import Profile

MAJOR = ("x-api-major", "1")
PROFILE = ("x-authorization-profile", "bound-v1")
SUPPORTED = [MAJOR, PROFILE]


def unsupported(component):
    """Header lines keep their order and repetition. A proxy can add either."""
    known, foreign = {"tower": ("poll", "ask"), "rooms": ("ask", "poll")}[component]
    return {
        "nothing declared": [],
        "major missing": [PROFILE],
        "profile missing": [MAJOR],
        "newer major": [("x-api-major", "2"), PROFILE],
        "unknown profile": [MAJOR, ("x-authorization-profile", "bound-v2")],
        "second major": [*SUPPORTED, ("x-api-major", "2")],
        "second profile": [*SUPPORTED, ("x-authorization-profile", "bound-v2")],
        "unknown requirement": [*SUPPORTED, ("x-require", "launch")],
        "listed requirement": [*SUPPORTED, ("x-require", known + ", launch")],
        "second requirement": [
            *SUPPORTED,
            ("x-require", known),
            ("x-require", "launch"),
        ],
        "other component": [*SUPPORTED, ("x-require", foreign)],
    }


@pytest.fixture
def ledger(tower):
    """Read every stored row in both schemas."""
    with psycopg.connect(ADMIN, autocommit=True) as db:
        tables = db.execute(
            """SELECT format('%I.%I',schemaname,tablename) FROM pg_tables
            WHERE schemaname IN ('tower','rooms') ORDER BY 1"""
        ).fetchall()
        assert len(tables) == 11
        rows = " UNION ALL ".join(
            f"SELECT '{name}',to_jsonb(t)::text FROM {name} t" for (name,) in tables
        )
        yield lambda: db.execute(rows + " ORDER BY 1,2").fetchall()


@pytest.fixture
def roster(actors):
    direct = frozenset({"direct"})
    return {
        **actors,
        "session-1": replace(
            actors["session-1"],
            profile=Profile(
                frozenset({"alice", "other"}), frozenset({"respond"}), direct
            ),
        ),
        "session-3": replace(
            actors["session-3"],
            profile=Profile(frozenset({"bot"}), frozenset({"initiate"}), direct),
        ),
    }


class Exchange:
    """Try each request with unsupported declarations and ambiguous identities first."""

    def __init__(self, http, ledger, resolved):
        self.http, self.ledger, self.resolved = http, ledger, resolved
        self.paths = set()

    def send(self, method, who, path, body=None):
        self.paths.add((method, "/api/" + path))
        before = self.ledger()

        def request(headers, tokens=(who,)):
            return self.http.request(
                method,
                "/api/" + path,
                json=body,
                headers=[*(("authorization", "Bearer " + t) for t in tokens), *headers],
            )

        self.resolved.clear()
        for label, headers in unsupported(path.split("/")[0]).items():
            response = request(headers)
            assert response.status_code == 409, (label, path)
            assert response.json() == {"error": "incompatible"}, (label, path)
            assert not self.resolved, (label, path)
            assert self.ledger() == before, (label, path)
        for tokens in ((), (who, who), (who, "bob"), ("bob", who)):
            response = request(SUPPORTED, tokens)
            assert response.status_code == 401, (tokens, path)
            assert response.json() == {"error": "sign_in"}, (tokens, path)
            assert not self.resolved, (tokens, path)
            assert self.ledger() == before, (tokens, path)
        response = request(SUPPORTED)
        assert response.status_code == 200, (path, response.text)
        return response.json(), self.ledger() != before

    def write(self, who, path, body=None, method="POST"):
        result, changed = self.send(method, who, path, body)
        assert changed, path
        return result

    def read(self, who, path, body=None):
        result, changed = self.send("POST" if body else "GET", who, path, body)
        assert not changed, path
        return result


def test_every_operation_refuses_before_any_write(rooms, delivery, roster, ledger):
    resolved = []

    def resolve(token):
        resolved.append(token)
        return roster.get(token)

    with (
        serve(rooms, delivery, SimpleNamespace(get=resolve)) as url,
        httpx.Client(base_url=url, trust_env=False) as http,
    ):
        x = Exchange(http, ledger, resolved)
        # A person asks an agent.
        x.write("session-1", "tower/renew")
        x.read("alice", "tower/discover")
        x.read("alice", "rooms/participants")
        new = {"title": "Question", "kind": "direct", "peer": "bot"}
        room = x.write("alice", "rooms", new)["room"]
        choice = {"session": "session-1", "recipient": "bot"}
        x.write("alice", f"tower/select/{room}", choice)
        post = {"body": "Which test is due?", "key": "asked", "recipient": "bot"}
        question = x.write("alice", f"rooms/{room}/messages", post)
        (event,) = x.read("session-1", "tower/poll")
        x.read("session-1", "rooms/events/fetch", event)
        x.write("session-1", "tower/delivered", event)
        x.write("session-1", "rooms/events/ack", event)
        reply = {**event, "key": "reply", "body": "The upgrade test"}
        x.write("session-1", "rooms/events/answer", reply)
        x.write("alice", f"rooms/{room}/confirm/{question['id']}")
        assert x.read("alice", f"rooms/{room}/receipt/asked")["answer"]
        x.read("alice", "rooms")
        x.read("alice", f"rooms/{room}/members")
        x.read("alice", f"rooms/{room}/messages")
        x.write("alice", f"rooms/{room}/membership", {"action": "archive"})
        # An agent asks an agent, with an automatic reply.
        x.write("session-3", "tower/renew")
        ask = {"recipient": "bot", "body": "Which test is next?", "key": "initiated"}
        x.write("session-3", "rooms/ask", ask)
        # The first poll assigns the only live session to a new conversation.
        (event,) = x.write("session-1", "tower/poll", method="GET")
        x.read("session-1", "rooms/events/auto-fetch", event)
        reply = {**event, "key": "auto", "body": "The recovery test"}
        x.write("session-1", "rooms/events/auto-answer", reply)
        answer = x.read("session-3", "rooms/outcome", {"key": "initiated"})["answer"]
        final = {"key": "initiated", "confirm": answer["id"]}
        x.write("session-3", "rooms/outcome", final)
        x.write("session-1", "tower/withdraw")

    # A new route must join the exchange above.
    routes = [
        r
        for r in create_app(rooms, delivery, resolve).routes
        if isinstance(r, APIRoute) and r.path.startswith("/api/")
    ]
    assert len(routes) == 18
    for route in routes:
        assert any(
            method in route.methods and route.path_regex.match(path)
            for method, path in x.paths
        ), route.path


@pytest.mark.parametrize("change", [{"major": 2}, {"auth": "bound-v2"}])
@pytest.mark.parametrize("moved,kept", [("tower", "rooms"), ("rooms", "tower")])
def test_components_negotiate_independently(server, monkeypatch, moved, kept, change):
    paths = {"tower": "/api/tower/discover", "rooms": "/api/rooms"}
    monkeypatch.setitem(INTERFACES, moved, {**INTERFACES[moved], **change})
    with httpx.Client(
        base_url=server, trust_env=False, headers={"authorization": "Bearer alice"}
    ) as http:
        offered = http.get("/capabilities").json()

        def status(component, desc):
            return http.get(
                paths[component],
                headers={
                    "x-api-major": str(desc["major"]),
                    "x-authorization-profile": desc["auth"],
                },
            ).status_code

        assert status(moved, offered[moved]) == status(kept, offered[kept]) == 200
        assert status(moved, offered[kept]) == status(kept, offered[moved]) == 409


def test_supported_requirements_combine(server):
    with httpx.Client(base_url=server, trust_env=False) as http:
        for requirement in (
            [("x-require", "list,history")],
            [("x-require", "list, history")],
            [("x-require", "list"), ("x-require", "history")],
        ):
            response = http.get(
                "/api/rooms",
                headers=[("authorization", "Bearer alice"), *SUPPORTED, *requirement],
            )
            assert response.status_code == 200, requirement


def test_advertised_windows_match_enforcement():
    assert INTERFACES["rooms"]["retry_seconds"] == RETRY
    assert INTERFACES["rooms"]["notification_seconds"] == NOTICE


def without(monkeypatch, *operations):
    desc = INTERFACES["rooms"]
    kept = [o for o in desc["operations"] if o not in operations]
    monkeypatch.setitem(INTERFACES, "rooms", {**desc, "operations": kept})


@pytest.mark.parametrize("missing", ["auto-fetch", "auto-answer"])
def test_receiver_leaves_unanswerable_question_untouched(
    rooms, delivery, roster, ledger, monkeypatch, missing
):
    without(monkeypatch, missing)
    with serve(rooms, delivery, roster) as url:
        receiver = Receiver(url, "session-1")
        try:
            receiver.renew()
            room = rooms.create(roster["alice"], "Question", "direct", "bot")
            rooms.post(roster["alice"], room, "Which test is due?", "asked", "bot")
            (event,) = receiver.poll()
            before = ledger()
            prompts = []

            def responder(author, body):
                prompts.append(body)
                return "The upgrade test"

            with pytest.raises(ValueError, match="incompatible"):
                receiver.automatic(event, responder)
            assert not prompts
            assert ledger() == before
        finally:
            receiver.close()


def test_receiver_withholds_unsupported_requests(server, ledger, monkeypatch):
    without(monkeypatch, "ask", "outcome", "membership", "auto-answer")
    receiver = Receiver(server, "session-1")
    try:
        sent = []
        receiver.http.event_hooks["request"].append(sent.append)
        before = ledger()
        for call in (
            lambda: receiver.ask("other", "Private question", "key"),
            lambda: receiver.outcome("key"),
            lambda: receiver.join("room"),
            lambda: receiver.listen(SimpleNamespace(is_set=lambda: False), None),
        ):
            with pytest.raises(ValueError, match="incompatible"):
                call()
        assert not sent
        assert ledger() == before
    finally:
        receiver.close()
