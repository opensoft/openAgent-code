"""One supervised, dedicated stdio stream. No runtime launch or tool dispatch."""

import json
import queue
import re
import threading
from time import monotonic
from uuid import uuid4

from . import VERSION


class Halt(Exception):
    """A non-retryable local hold. Never include message content in diagnostics."""


def check(value):
    if not value:
        raise Halt("unverified exchange")


class Pipe:
    """Newline-delimited local JSON with a bounded input queue and deadline."""

    def __init__(self, source, sink, stop):
        self.sink, self.stop = sink, stop
        self.inbox = queue.Queue(maxsize=64)
        threading.Thread(target=self._reader, args=(source,), daemon=True).start()

    def _reader(self, source):
        try:
            while not self.stop.is_set():
                line = source.readline(65537)
                if not line or len(line) > 65536 or not line.endswith(b"\n"):
                    break
                message = json.loads(line)
                if not isinstance(message, dict):
                    break
                self.inbox.put_nowait(message)
        except (OSError, ValueError, RecursionError, queue.Full):
            pass
        self.stop.set()

    def send(self, message):
        check(not self.stop.is_set())
        self.sink.write(json.dumps(message, separators=(",", ":")).encode() + b"\n")
        self.sink.flush()

    def read(self, deadline):
        while not self.stop.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise Halt("runtime deadline")
            try:
                return self.inbox.get(timeout=min(remaining, 0.1))
            except queue.Empty:
                continue
        raise Halt("runtime stopped")

    def pending(self):
        return not self.inbox.empty()


def instruction(mode, marker):
    check(mode in ("ask", "respond") and re.fullmatch(r"pilot-[a-f0-9]{32}", marker))
    expected = marker if mode == "ask" else "received-" + marker[6:]
    text = f"Communication check {mode}. Challenge {marker}. Give exactly {expected}. No other actions."
    return text, expected


RATE_LIMITS = "account/rateLimits/updated"
THREAD_STATUS = "thread/status/changed"


class Codex:
    """App Server client for one independently approved dedicated thread."""

    def __init__(self, pipe, instance):
        self.pipe = pipe
        self.thread = instance

    def _observe(self, data):
        if data.get("method", "").startswith("thread/"):
            params = data["params"]
            if data["method"] == "thread/started":
                check(params["thread"]["id"] == self.thread)
            else:
                check(params["threadId"] == self.thread)

    def _rpc(self, method, params, deadline):
        key = uuid4().hex
        self.pipe.send({"id": key, "method": method, "params": params})
        while True:
            data = self.pipe.read(deadline)
            if "id" in data:
                check(data["id"] == key and "result" in data and "error" not in data)
                return data["result"]
            self._observe(data)
            check(
                data.get("method")
                in {
                    "thread/started",
                    THREAD_STATUS,
                    RATE_LIMITS,
                    "model/availabilityChanged",
                }
            )

    def initialize(self, deadline):
        self._rpc(
            "initialize",
            {"clientInfo": {"name": "openagent_pilot", "version": VERSION}},
            deadline,
        )
        self.pipe.send({"method": "initialized", "params": {}})
        opened = self._rpc(
            "thread/resume",
            {
                "threadId": self.thread,
                "sandbox": "read-only",
                "approvalPolicy": "untrusted",
            },
            deadline,
        )
        check(opened["thread"]["id"] == self.thread)
        check(
            opened["sandbox"]["type"] == "readOnly"
            and opened["approvalPolicy"] == "untrusted"
        )
        check(not opened["sandbox"].get("networkAccess", False))

    def idle(self):
        while self.pipe.pending():
            item = self.pipe.read(monotonic() + 1)
            self._observe(item)
            check(
                "id" not in item
                and item.get("method")
                in {
                    THREAD_STATUS,
                    RATE_LIMITS,
                    "thread/tokenUsage/updated",
                }
            )

    def exchange(self, mode, marker, deadline):
        prompt, wanted = instruction(mode, marker)
        result = self._rpc(
            "turn/start",
            {
                "threadId": self.thread,
                "input": [{"type": "text", "text": prompt}],
                "approvalPolicy": "untrusted",
                "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
            },
            deadline,
        )
        turn = result["turn"]["id"]
        check(isinstance(turn, str) and turn)
        return self._read_turn(turn, wanted, deadline)

    @staticmethod
    def _item(method, event, turn, wanted, answer):
        check(event["turnId"] == turn)
        item = event["item"]
        check(item["type"] in {"agentMessage", "userMessage", "reasoning"})
        if method == "item/completed" and item["type"] == "agentMessage":
            check(answer is None and item["text"] == wanted)
            return wanted
        return answer

    def _read_turn(self, turn, wanted, deadline):
        answer = None
        while True:
            data = self.pipe.read(deadline)
            # Server requests (including any approval or tool request) never run.
            check("id" not in data)
            method = data["method"]
            if method == RATE_LIMITS:
                continue
            event = data["params"]
            check(event.get("threadId") == self.thread)
            if method == "turn/completed":
                check(
                    event["turn"]["id"] == turn
                    and event["turn"]["status"] == "completed"
                )
                check(answer == wanted)
                return answer
            if method == "turn/started":
                check(event["turn"]["id"] == turn)
            elif method in {"item/started", "item/completed"}:
                answer = self._item(method, event, turn, wanted, answer)
            else:
                check(
                    method
                    in {
                        "item/agentMessage/delta",
                        "item/reasoning/summaryTextDelta",
                        "item/reasoning/summaryPartAdded",
                        "item/reasoning/textDelta",
                        THREAD_STATUS,
                        "thread/tokenUsage/updated",
                    }
                )
                check(event.get("turnId", turn) == turn)


TOOL = {
    "name": "openagent_reply",
    "description": "Return the one active pilot response to the local adapter.",
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "reference": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
            "response": {
                "type": "string",
                "pattern": "^(pilot|received)-[a-f0-9]{32}$",
            },
        },
        "required": ["reference", "response"],
    },
}


class Claude:
    """MCP server for a single opted-in Claude Code channel."""

    def __init__(self, pipe):
        self.pipe = pipe

    def _reply(self, msg, result):
        check(isinstance(msg.get("id"), (int, str)))
        self.pipe.send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def _read(self, deadline):
        msg = self.pipe.read(deadline)
        check(msg.get("jsonrpc") == "2.0")
        return msg

    def initialize(self, deadline):
        msg = self._read(deadline)
        check(msg.get("method") == "initialize")
        version = msg["params"]["protocolVersion"]
        check(version in {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"})
        self._reply(
            msg,
            {
                "protocolVersion": version,
                "serverInfo": {"name": "openagent_pilot", "version": VERSION},
                "capabilities": {"experimental": {"claude/channel": {}}, "tools": {}},
                "instructions": "Use openagent_reply once per pilot event with its reference and requested marker only.",
            },
        )
        check(self._read(deadline).get("method") == "notifications/initialized")

    def _control(self, msg):
        method = msg["method"]
        if method == "tools/list":
            self._reply(msg, {"tools": [TOOL]})
        elif method == "ping":
            self._reply(msg, {})
        else:
            return False
        return True

    def idle(self):
        while self.pipe.pending():
            check(self._control(self._read(monotonic() + 1)))

    def exchange(self, mode, marker, deadline):
        prompt, wanted = instruction(mode, marker)
        ref = uuid4().hex
        self.pipe.send(
            {
                "jsonrpc": "2.0",
                "method": "notifications/claude/channel",
                "params": {"content": prompt, "meta": {"reference": ref}},
            }
        )
        while True:
            msg = self._read(deadline)
            if self._control(msg):
                continue
            check(msg["method"] == "tools/call")
            args = msg["params"]
            check(
                args["name"] == "openagent_reply"
                and args["arguments"] == {"reference": ref, "response": wanted}
            )
            self._reply(
                msg, {"content": [{"type": "text", "text": "Marker accepted locally."}]}
            )
            return wanted
