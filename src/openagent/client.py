"""Independent pull client for an authorized adapter. Message text stays data."""

from collections import OrderedDict
from time import monotonic

import httpx


class Receiver:
    def __init__(self, origin, token):
        self._declined = OrderedDict()
        self.http = httpx.Client(
            base_url=origin,
            trust_env=False,
            headers={
                "Authorization": "Bearer " + token,
                "X-API-Major": "1",
                "X-Authorization-Profile": "bound-v1",
            },
        )
        try:
            caps = self.http.get("/capabilities").raise_for_status().json()
            for name, required in {
                "tower": {"renew", "poll", "delivered", "withdraw"},
                "rooms": {"fetch", "ack", "answer"},
            }.items():
                desc = caps[name]
                if (
                    desc["major"] != 1
                    or desc["auth"] != "bound-v1"
                    or not required.issubset(desc["operations"])
                ):
                    raise ValueError("incompatible")
            self._operations = frozenset(caps["rooms"]["operations"])
        except Exception:
            self.close()
            raise

    def close(self):
        self.http.close()

    def renew(self):
        return self.http.post("/api/tower/renew").raise_for_status().json()

    def withdraw(self):
        self.http.post("/api/tower/withdraw").raise_for_status()

    def poll(self, after=""):
        return (
            self.http.get("/api/tower/poll", params={"after": after})
            .raise_for_status()
            .json()
        )

    def receive(self, event):
        self.http.post("/api/tower/delivered", json=event).raise_for_status()
        return (
            self.http.post("/api/rooms/events/fetch", json=event)
            .raise_for_status()
            .json()
        )

    def acknowledge(self, event):
        self.http.post("/api/rooms/events/ack", json=event).raise_for_status()

    def answer(self, event, text):
        return (
            self.http.post(
                "/api/rooms/events/answer",
                json={**event, "key": "answer-" + event["event"], "body": text},
            )
            .raise_for_status()
            .json()
        )

    def ask(self, recipient, body, key):
        return self._send("ask", {"recipient": recipient, "body": body, "key": key})

    def outcome(self, key, confirm=None):
        return self._send("outcome", {"key": key, "confirm": confirm})

    def join(self, room, action="join"):
        return self._send(room + "/membership", {"action": action})

    def _supported(self, *operations):
        """Refuse locally. No conversation data leaves for an absent operation."""
        if not self._operations.issuperset(operations):
            raise ValueError("incompatible")

    def _send(self, path, payload):
        operation = path.rsplit("/", 1)[-1]
        self._supported(operation)
        return (
            self.http.post(
                "/api/rooms/" + path,
                json=payload,
                headers={"X-Require": operation},
            )
            .raise_for_status()
            .json()
        )

    def automatic(self, event, responder):
        """Fetch only with a current server grant. Responder receives plain data."""
        # Delivery and acknowledgement must not commit without a way to answer.
        self._supported("auto-fetch", "auto-answer")
        key = event["event"], event["generation"]
        if self._declined.get(key, 0) > monotonic():
            return None
        message = self._send("events/auto-fetch", event)
        text = responder(message["author"], message["body"])
        if text is None:
            # Remember only the opaque reference for the notification lifetime.
            self._declined[key] = monotonic() + 300
            if len(self._declined) > 512:
                self._declined.popitem(last=False)
            return None
        self.http.post("/api/tower/delivered", json=event).raise_for_status()
        self.acknowledge(event)
        return self._send(
            "events/auto-answer",
            {**event, "key": "answer-" + event["event"], "body": text},
        )

    def listen(self, stop, responder, *, interval=2, ready=None):
        """Bounded polling with backoff. A stopped or withdrawn session cannot renew itself."""
        if interval <= 0:
            raise ValueError("positive polling interval required")
        self._supported("auto-fetch", "auto-answer")
        renewal = 0
        delay = interval
        while not stop.is_set():
            try:
                if monotonic() >= renewal:
                    self.renew()
                    renewal = monotonic() + 25
                self._pass(stop, responder)
                delay = interval
                if ready:
                    ready.set()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise
                delay = min(30, delay * 2)
            except httpx.TransportError:
                delay = min(30, delay * 2)
            stop.wait(delay)

    def _pass(self, stop, responder):
        cursor = ""
        while not stop.is_set():
            batch = self.poll(cursor)
            for event in batch:
                if stop.is_set():
                    return
                try:
                    self.automatic(event, responder)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in (404, 409):
                        raise
            if len(batch) < 50:
                return
            cursor = batch[-1]["event"]
