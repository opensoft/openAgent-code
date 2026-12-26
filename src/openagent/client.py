"""Independent pull client for an authorized adapter. Message text stays data."""

import httpx


class Receiver:
    def __init__(self, origin, token):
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
