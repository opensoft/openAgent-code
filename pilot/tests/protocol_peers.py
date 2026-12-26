"""Deterministic protocol peers for local testing. Never call a model or shell."""

import json
import re
import subprocess
import sys
import threading
from uuid import uuid4

from lab import LAB


def response(text):
    match = re.fullmatch(
        r"Communication check (ask|respond)\. Challenge (pilot-[0-9a-f]{32})\. Give exactly ((?:received|pilot)-[0-9a-f]{32})\. No other actions\.",
        text,
    )
    assert match
    return match[1], match[3]


class Peer:
    def __init__(self, name):
        self.name = name
        self.prompt_count = 0
        self.started = threading.Event()
        self.slow = threading.Event()
        self.error = None
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "openagent_pilot.adapter",
                str(LAB / name),
                str(LAB / name / "test.sqlite"),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.thread = threading.Thread(target=self.driver, daemon=True)
        self.thread.start()

    def send(self, payload):
        self.process.stdin.write(json.dumps(payload).encode() + b"\n")
        self.process.stdin.flush()

    def read(self):
        line = self.process.stdout.readline()
        if not line:
            raise EOFError
        return json.loads(line)

    def driver(self):
        try:
            if self.name == "beta":
                self.claude()
            else:
                self.codex()
        except EOFError:
            return
        except (AssertionError, ValueError, OSError, KeyError, TypeError) as exc:
            self.error = type(exc).__name__

    def codex(self):
        hello = self.read()
        assert hello["method"] == "initialize"
        self.send({"id": hello["id"], "result": {"userAgent": "synthetic"}})
        assert self.read()["method"] == "initialized"
        resume = self.read()
        thread = "dedicated-" + self.name
        assert resume["method"] == "thread/resume"
        assert resume["params"] == {
            "threadId": thread,
            "sandbox": "read-only",
            "approvalPolicy": "untrusted",
        }
        self.send(
            {
                "id": resume["id"],
                "result": {
                    "thread": {"id": thread},
                    "sandbox": {"type": "readOnly", "networkAccess": False},
                    "approvalPolicy": "untrusted",
                },
            }
        )
        self.started.set()
        while True:
            msg = self.read()
            assert msg["method"] == "turn/start"
            params = msg["params"]
            assert (
                params["threadId"] == thread
                and params["sandboxPolicy"]["type"] == "readOnly"
            )
            assert params["sandboxPolicy"]["networkAccess"] is False
            mode, output = response(params["input"][0]["text"])
            self.prompt_count += 1
            tid = uuid4().hex
            self.send({"id": msg["id"], "result": {"turn": {"id": tid}}})
            if self.name == "gamma" and mode == "respond" and not self.slow.is_set():
                self.slow.set()
                try:
                    self.process.wait(timeout=16)
                    return
                except subprocess.TimeoutExpired:
                    pass
            self.send(
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": thread,
                        "turnId": tid,
                        "item": {"type": "agentMessage", "text": output},
                    },
                }
            )
            self.send(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": thread,
                        "turn": {"id": tid, "status": "completed"},
                    },
                }
            )

    def claude(self):
        self.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )
        caps = self.read()["result"]["capabilities"]
        assert caps == {"experimental": {"claude/channel": {}}, "tools": {}}
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        (tool,) = self.read()["result"]["tools"]
        assert tool["name"] == "openagent_reply"
        self.started.set()
        while True:
            msg = self.read()
            assert msg["method"] == "notifications/claude/channel"
            params = msg["params"]
            _, output = response(params["content"])
            self.prompt_count += 1
            args = {"reference": params["meta"]["reference"], "response": output}
            self.send(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "openagent_reply", "arguments": args},
                }
            )
            assert self.read()["result"]["content"][0]["type"] == "text"

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.thread.join(1)
        assert not self.error, (self.name, self.error)
        self.process.stdout.close()
        self.process.stderr.close()
