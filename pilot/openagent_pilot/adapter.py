"""A supervised participant loop. The only network client is the approved RC1 API."""

import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pydantic import Field, model_validator

from openagent.client import Receiver

from .identity import (
    Binding,
    Intent,
    Key,
    Name,
    Record,
    Ticket,
    fingerprint,
    read_record,
)
from .protocols import Claude, Codex, Halt, Pipe, check

ENDPOINT_FILE = "endpoint.json"
PERMIT_FILE = "permit.json"


class Endpoint(Record):
    scope: Name
    revision: Name
    origin: str
    member: Binding
    peers: list[Name] = Field(min_length=2, max_length=2)
    tools_disabled: bool

    @model_validator(mode="after")
    def constrained(self):
        url = urlsplit(self.origin)
        if not self.tools_disabled or self.member.runtime == "browser":
            raise ValueError("communication supervisor required")
        if len(set(self.peers)) != 2 or self.member.alias in self.peers:
            raise ValueError("invalid peers")
        if (
            not url.hostname
            or url.username
            or url.password
            or url.path
            or url.query
            or url.fragment
        ):
            raise ValueError("expected bare service origin")
        if self.origin != "http://127.0.0.1:8080" and url.scheme != "https":
            raise ValueError("HTTPS required")
        return self


class Permit(Record):
    enabled: bool
    binding: str
    issued: int
    expires: int
    ticket: Ticket = Field(repr=False)
    initiate: Intent | None = None
    general: Key | None = None


class LocalAuth(httpx.Auth):
    def __init__(self, root, endpoint):
        self.root, self.endpoint = root, endpoint
        self.stamp = fingerprint(endpoint.scope, endpoint.revision, endpoint.member)

    def current(self):
        check(read_record(self.root / ENDPOINT_FILE, Endpoint) == self.endpoint)
        permit = read_record(self.root / PERMIT_FILE, Permit)
        check(permit.enabled and permit.binding == self.stamp)
        check(permit.issued <= time.time() < permit.expires <= permit.issued + 60)
        return permit

    def auth_flow(self, request):
        check(str(request.url).startswith(self.endpoint.origin + "/"))
        p = self.current()
        request.headers["Authorization"] = "Bearer " + self.stamp + "." + p.ticket
        yield request


class Journal:
    """Store opaque IDs and completion only. An uncertain turn requires operator review."""

    def __init__(self, db):
        self.db = db
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS turns(ref TEXT PRIMARY KEY,done INTEGER NOT NULL)"
            )
        check(not db.execute("SELECT 1 FROM turns WHERE done=0").fetchone())

    def begin(self, ref):
        with self.db:
            return (
                self.db.execute(
                    "INSERT OR IGNORE INTO turns VALUES (?,0)", (ref,)
                ).rowcount
                == 1
            )

    def complete(self, ref):
        with self.db:
            check(
                self.db.execute(
                    "UPDATE turns SET done=1 WHERE ref=? AND done=0", (ref,)
                ).rowcount
                == 1
            )


def renew(client):
    lease = client.renew()
    seconds = lease["until_at"] - time.time()
    check(seconds > 2)
    return min(5.0, seconds / 3)


@contextmanager
def supervised(client, stop):
    # A blocked model call cannot starve renewal. Failure interrupts the stdio wait.
    def heartbeat(delay):
        try:
            while not stop.wait(delay):
                delay = renew(client)
        except (Halt, httpx.HTTPError, ValueError, TypeError, OSError, KeyError):
            return
        finally:
            stop.set()

    thread = threading.Thread(target=heartbeat, args=(renew(client),), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=6)
        check(not thread.is_alive())


class Runner:
    def __init__(self, client, auth, bridge, stop, journal):
        self.client, self.auth, self.bridge = client, auth, bridge
        self.stop, self.journal = stop, journal
        self.joined = None

    def receive(self, event):
        ref = "in-" + event["event"]
        check(self.journal.begin(ref))
        deadline = time.monotonic() + 120

        def respond(author, marker):
            check(not self.stop.is_set())
            self.auth.current()
            result = self.bridge.exchange("respond", marker, deadline)
            check(not self.stop.is_set() and time.monotonic() < deadline)
            self.auth.current()
            return result

        check(self.client.automatic(event, respond))
        self.journal.complete(ref)

    def initiate(self, intent):
        check(intent.peer in self.auth.endpoint.peers)
        ref = "out-" + intent.key
        if not self.journal.begin(ref):
            return
        deadline = time.monotonic() + 120
        marker = self.bridge.exchange("ask", "pilot-" + intent.key, deadline)
        check(not self.stop.is_set() and time.monotonic() < deadline)
        check(self.auth.current().initiate == intent)
        request = self.client.ask(intent.peer, marker, intent.key)
        while not self.stop.is_set() and time.monotonic() < deadline:
            self.bridge.idle()
            outcome = self.client.outcome(intent.key)
            check(outcome["id"] == request["id"] and not outcome["expired"])
            answer = outcome["answer"]
            if answer:
                check(
                    answer["author"] == intent.peer
                    and answer["parent"] == request["id"]
                )
                check(answer["body"] == "received-" + intent.key)
                check(
                    self.client.outcome(intent.key, answer["id"])["confirmed"]
                    is not None
                )
                self.journal.complete(ref)
                return
            self.stop.wait(0.25)
        raise Halt("unconfirmed exchange")

    def tick(self):
        self.bridge.idle()
        permit = self.auth.current()
        if permit.general and self.joined != permit.general:
            join_ref = "join-" + permit.general
            if self.journal.begin(join_ref):
                self.client.join(permit.general)
                self.journal.complete(join_ref)
            self.joined = permit.general
        events = self.client.poll()
        check(len(events) <= 1)
        if events:
            self.receive(events[0])
        elif permit.initiate:
            self.initiate(permit.initiate)


def verify_capabilities(client):
    caps = client.http.get("/capabilities").raise_for_status().json()
    for name, operations in {
        "rooms": {"membership", "ask", "outcome", "auto-fetch", "auto-answer", "ack"},
        "tower": {"poll", "renew", "delivered"},
    }.items():
        check(operations.issubset(caps[name]["operations"]))


def supervisor_paths():
    # Launch in a dedicated supervisor-owned working directory, one per binding.
    check(len(sys.argv) == 1)
    base = Path.cwd()
    root = base / "input"
    state = base / "state"
    for folder in (root, state):
        check(folder.is_dir() and not folder.is_symlink())
    journal = state / "turns.sqlite"
    for file in (root / ENDPOINT_FILE, root / PERMIT_FILE, journal):
        check(not file.is_symlink())
    return root, journal


def run(source, sink):
    root, store = supervisor_paths()
    endpoint = read_record(root / ENDPOINT_FILE, Endpoint)
    auth = LocalAuth(root, endpoint)
    auth.current()
    stop = threading.Event()
    with (
        closing(sqlite3.connect(store)) as db,
        closing(Receiver(endpoint.origin, "pending")) as client,
    ):
        journal = Journal(db)
        del client.http.headers["Authorization"]
        client.http.auth = auth
        verify_capabilities(client)
        check(
            client.http.get("/pilot/participant").raise_for_status().json()
            == {"state": "bound"}
        )
        pipe = Pipe(source, sink, stop)
        bridge = (
            Codex(pipe, endpoint.member.instance)
            if endpoint.member.runtime == "codex"
            else Claude(pipe)
        )
        runner = Runner(client, auth, bridge, stop, journal)
        bridge.initialize(time.monotonic() + 15)
        with supervised(client, stop):
            while not stop.is_set():
                runner.tick()
                stop.wait(0.5)
        raise Halt("renewal or runtime stopped")


if __name__ == "__main__":
    try:
        import os

        os.umask(0o077)

        with os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0) as incoming:
            run(incoming, sys.stdout.buffer)
    except (
        Halt,
        httpx.HTTPError,
        sqlite3.Error,
        ValueError,
        KeyError,
        OSError,
        TypeError,
    ):
        print(
            "Pilot adapter held. Reconcile outstanding operations before restart.",
            file=sys.stderr,
        )
        sys.exit(1)
