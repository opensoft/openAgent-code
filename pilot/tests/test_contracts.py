"""Fail-closed tests of the installed companion. Synthetic inputs only."""

import io
import secrets
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from lab import AGENTS, ORIGIN, PEOPLE, make_plan, project, put, stamp
from openagent_pilot.adapter import (
    Endpoint,
    Journal,
    LocalAuth,
    Runner,
    supervisor_paths,
)
from openagent_pilot.identity import Admission, Plan
from openagent_pilot.protocols import Claude, Codex, Halt, Pipe, instruction
from openagent_pilot.service import dsn

KEY = "a" * 32
MARKER = "pilot-" + KEY


class Policy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.policy = self.root / "plan.json"
        self.state = self.root / "projection.json"
        self.plan = make_plan()
        self.keys = {name: secrets.token_urlsafe(32) for name in PEOPLE}
        self.member = self.plan["members"][1]
        self.stamp = stamp(self.plan, self.member)
        self.ticket = self.stamp + "." + self.keys["alpha"]
        self.now = int(time.time())
        put(self.policy, self.plan)
        self.initial = self.snapshot()
        put(self.state, self.initial)
        self.admission = Admission(self.policy, self.state, lambda: self.now)

    def snapshot(self):
        return project(self.plan, self.keys)

    def reject(self, state):
        put(self.state, state)
        self.assertFalse(self.admission.active())
        self.assertIsNone(self.admission.resolve(self.ticket))

    def test_supervisor_rejects_path_arguments(self):
        with patch("sys.argv", ["adapter", "config", "store"]), self.assertRaises(Halt):
            supervisor_paths()

    def test_private_journal_and_input_roots(self):
        config = self.root / "input"
        config.mkdir()
        state = self.root / "state"
        state.mkdir()
        with (
            patch("sys.argv", ["adapter"]),
            patch.object(Path, "cwd", return_value=self.root),
        ):
            journal = state / "turns.sqlite"
            self.assertEqual(supervisor_paths(), (config, journal))
            journal.symlink_to(self.root / "other")
            with self.assertRaises(Halt):
                supervisor_paths()
            journal.unlink()
            (config / "permit.json").symlink_to(self.root / "other")
            with self.assertRaises(Halt):
                supervisor_paths()

    def test_roles_and_budget(self):
        human = self.admission.resolve(self.keys["human"])
        self.assertTrue(human.operator and not human.session and not human.grant)
        agent = self.admission.resolve(self.ticket)
        self.assertEqual(
            agent.profile.operations, {"participate", "respond", "initiate"}
        )
        self.assertFalse(agent.operator)
        self.assertEqual(agent.budget, 2)
        self.assertIsNone(agent.initiate)
        self.assertEqual(
            agent.proof_until, self.initial["participants"][1]["proof_until"]
        )

    def test_no_ticket_or_binding_substitution(self):
        for wrong in (
            "." + self.keys["human"],
            self.keys["alpha"],
            self.stamp + "." + self.keys["beta"],
            self.ticket + ".",
            self.ticket + "x",
        ):
            self.assertIsNone(self.admission.resolve(wrong))
        self.keys["alpha"] = secrets.token_urlsafe(32)
        put(self.state, self.snapshot())
        self.assertIsNone(self.admission.resolve(self.ticket))
        self.assertEqual(
            self.admission.resolve(self.stamp + "." + self.keys["alpha"]).name, "alpha"
        )

    def test_delegated_decisions_must_match(self):
        for field in ("tenant", "audience", "scope", "issuer", "revision"):
            self.reject({**self.snapshot(), field: "changed"})
        for field in self.member:
            state = self.snapshot()
            state["participants"][1]["binding"] = {**self.member, field: "changed"}
            self.reject(state)

    def test_roster_and_window(self):
        for field in ("alias", "subject", "grant", "session", "instance"):
            plan = make_plan()
            plan["members"][2][field] = plan["members"][1][field]
            with self.assertRaises(ValueError):
                Plan(**plan)
        with self.assertRaises(ValueError):
            Plan(**{**self.plan, "end": self.now + 2701})
        plan = make_plan()
        plan["members"][-1]["device"] = "first"
        with self.assertRaises(ValueError):
            Plan(**plan)

    def test_complete_unambiguous_roster_required(self):
        rows = self.snapshot()["participants"]
        self.reject({**self.snapshot(), "participants": rows[:3]})
        self.reject({**self.snapshot(), "participants": [rows[0], *rows[:3]]})
        rows[2]["digest"] = rows[1]["digest"]
        self.reject({**self.snapshot(), "participants": rows})

    def test_future_stale_expired_and_disabled(self):
        for diff in (
            {"issued": self.now + 1},
            {"expires": self.now},
            {"expires": self.now + 65},
            {"enabled": False},
            {"extra": True},
        ):
            self.reject({**self.snapshot(), **diff})
        for diff in (
            {"proof_until": self.now},
            {"issued": self.now + 1},
            {"expires": self.now},
            {"consent": False},
            {"communication_only": False},
        ):
            state = self.snapshot()
            state["participants"][1].update(diff)
            self.reject(state)

    def test_unknown_missing_and_changed_input_hold(self):
        self.state.unlink()
        self.assertFalse(self.admission.active())
        self.state.write_bytes(b"{" * 33000)
        self.assertFalse(self.admission.active())
        self.state.write_bytes(b"{")
        self.assertFalse(self.admission.active())
        put(self.state, self.snapshot())
        put(self.policy, {**self.plan, "end": self.plan["end"] - 1})
        self.assertFalse(self.admission.active())

    def test_one_scheduled_sender(self):
        state = self.snapshot()
        for target in ("human", "alpha", "absent"):
            state["participants"][1]["initiate"] = {"peer": target, "key": KEY}
            self.reject(state)
        state["participants"][1]["initiate"] = {"peer": "gamma", "key": KEY}
        put(self.state, state)
        self.assertEqual(self.admission.resolve(self.ticket).initiate.peer, "gamma")
        state["participants"][2]["initiate"] = {"peer": "alpha", "key": KEY}
        self.reject(state)

    def test_local_authorization_and_rotation(self):
        cfg = {
            "origin": ORIGIN,
            "member": self.member,
            "scope": self.plan["scope"],
            "revision": self.plan["revision"],
            "peers": list(AGENTS[1:]),
            "tools_disabled": True,
        }
        for bad in (
            {"origin": "http://service.invalid"},
            {"origin": "https://user@service.invalid"},
            {"tools_disabled": False},
            {"peers": ["alpha", "beta"]},
        ):
            with self.assertRaises(ValueError):
                Endpoint(**{**cfg, **bad})
        put(self.root / "endpoint.json", cfg)
        auth = LocalAuth(self.root, Endpoint(**cfg))
        permit = {
            "enabled": True,
            "binding": self.stamp,
            "issued": self.now - 1,
            "expires": self.now + 30,
            "ticket": self.keys["alpha"],
        }
        path = self.root / "permit.json"
        put(path, permit)

        def header(url):
            return next(auth.auth_flow(httpx.Request("GET", url))).headers[
                "Authorization"
            ]

        self.assertTrue(
            secrets.compare_digest(header(ORIGIN + "/api"), "Bearer " + self.ticket)
        )
        other = secrets.token_urlsafe(32)
        put(path, {**permit, "ticket": other})
        self.assertTrue(header(ORIGIN + "/api").endswith(other))
        with self.assertRaises(Halt):
            header("https://other.invalid/api")
        for diff in ({"binding": "other"}, {"enabled": False}, {"expires": self.now}):
            put(path, {**permit, **diff})
            with self.assertRaises(Halt):
                auth.current()

    def test_no_answer_if_consent_changes_during_turn(self):
        client = Mock()

        def dispatch(event, respond):
            answer = respond("human", MARKER)
            client.answer(event, answer)

        client.automatic.side_effect = dispatch
        auth = Mock()
        auth.current.side_effect = [True, Halt("withdrawn")]
        bridge = Mock()
        bridge.exchange.return_value = "received-" + KEY
        with closing(sqlite3.connect(":memory:")) as db:
            runner = Runner(client, auth, bridge, threading.Event(), Journal(db))
            with self.assertRaises(Halt):
                runner.receive({"event": KEY, "generation": 1})
            bridge.exchange.assert_called_once()
            client.answer.assert_not_called()
            with self.assertRaises(Halt):
                Journal(db)

    def test_completed_and_uncertain_restart(self):
        path = self.root / "state.db"
        with closing(sqlite3.connect(path)) as db:
            journal = Journal(db)
            self.assertTrue(journal.begin("first"))
            journal.complete("first")
        with closing(sqlite3.connect(path)) as db:
            journal = Journal(db)
            self.assertFalse(journal.begin("first"))
            self.assertTrue(journal.begin("second"))
        with closing(sqlite3.connect(path)) as db, self.assertRaises(Halt):
            Journal(db)

    def test_database_transport(self):
        for value in (
            "",
            "host=db.invalid",
            "host=db.invalid sslmode=require",
            "hostaddr=127.0.0.1 host=db.invalid sslmode=verify-full",
        ):
            (self.root / "rooms.dsn").write_text(
                "user=oa_rooms dbname=fixture " + value
            )
            with self.assertRaises(ValueError):
                dsn(self.root, "rooms")


class Protocol(unittest.TestCase):
    def test_no_freeform_prompt(self):
        for marker in ("message", MARKER + " extra", MARKER + "\n", MARKER.upper()):
            with self.assertRaises(Halt):
                instruction("respond", marker)

    def test_untrusted_codex_turns(self):
        for event in (
            {"id": 1, "method": "item/commandExecution/requestApproval"},
            {
                "method": "turn/started",
                "params": {"threadId": "other", "turn": {"id": "t"}},
            },
            {
                "method": "turn/completed",
                "params": {"threadId": "one", "turn": {"id": "t", "status": "failed"}},
            },
            {
                "method": "item/completed",
                "params": {
                    "threadId": "one",
                    "turnId": "other",
                    "item": {"type": "agentMessage", "text": MARKER},
                },
            },
            {
                "method": "item/completed",
                "params": {
                    "threadId": "one",
                    "turnId": "t",
                    "item": {"type": "commandExecution"},
                },
            },
            {
                "method": "item/completed",
                "params": {
                    "threadId": "one",
                    "turnId": "t",
                    "item": {"type": "agentMessage", "text": "unapproved"},
                },
            },
        ):
            wire = Mock()
            peer = Codex(wire, "one")
            peer._rpc = Mock(return_value={"turn": {"id": "t"}})
            wire.read.return_value = event
            deadline = time.monotonic() + 1
            with self.assertRaises(Halt):
                peer.exchange("ask", MARKER, deadline)
            wire.send.assert_not_called()

    def test_claude_rejects_wrong_reference_and_other_tools(self):
        for name in ("other", "openagent_reply"):
            wire = Mock()
            wire.read.return_value = {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 1,
                "params": {
                    "name": name,
                    "arguments": {"reference": "stale", "response": MARKER},
                },
            }
            peer = Claude(wire)
            deadline = time.monotonic() + 1
            with self.assertRaises(Halt):
                peer.exchange("ask", MARKER, deadline)
            wire.send.assert_called_once()

    def test_closed_malformed_oversized_or_stalled_transport(self):
        for data in (b"", b"oops\n", b"{}" * 40000 + b"\n", b"[]\n"):
            stop = threading.Event()
            wire = Pipe(io.BytesIO(data), io.BytesIO(), stop)
            self.assertTrue(stop.wait(1))
            deadline = time.monotonic() + 1
            with self.assertRaises(Halt):
                wire.read(deadline)
        stalled = Mock(stop=threading.Event())
        deadline = time.monotonic() - 1
        with self.assertRaises(Halt):
            Pipe.read(stalled, deadline)


if __name__ == "__main__":
    unittest.main()
