"""Pull relay for persistent opaque notifications. No background command runner."""

from .conversation import authorized
from .rooms import require
from .tower import Refusal


class Delivery:
    def __init__(self, rooms, enabled=lambda: True):
        self.rooms = rooms
        self.enabled = enabled

    def _live(self, a):
        require(self.enabled() and a.session and a.proof_until > self.rooms.clock())

    def _check(self, db, a, room, generation):
        self._live(a)
        require(
            db.execute(
                """SELECT tower.current_receiver(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS valid""",
                (
                    a.scope,
                    a.name,
                    a.session,
                    room,
                    generation,
                    self.rooms.clock(),
                    a.device,
                    a.runtime,
                    a.registration,
                ),
            ).fetchone()["valid"]
        )

    def poll(self, a, after=""):
        self._live(a)
        if not self.rooms.tower.active(a):
            return []
        # One relay pass. Every event is deduplicated by its durable ID and generation.
        result = []
        with self.rooms.db() as db:
            events = db.cursor(name="notifications")
            events.itersize = 50
            events.execute(
                """SELECT m.room_id,o.event,o.expires,m.seq
                FROM rooms.outbox o JOIN rooms.message m ON m.id=o.message_id
                JOIN rooms.room r ON r.id=m.room_id
                JOIN rooms.member b ON b.room_id=r.id AND b.principal=m.recipient
                WHERE r.scope=%s AND m.recipient=%s AND b.state='joined'
                AND m.seq>=b.first_seq AND m.seq>r.floor AND NOT r.closed
                AND NOT o.completed AND o.expires>%s AND o.event>%s ORDER BY o.event""",
                (a.scope, a.name, self.rooms.clock(), after),
            )
            for event in events:
                room = event["room_id"]
                with self.rooms.db() as db:
                    r = self.rooms.access(db, a, room)
                    if r["closed"] or event["seq"] < max(
                        r["first_seq"], r["floor"] + 1
                    ):
                        continue
                    target = self.rooms.tower.route(a.scope, room, a.name)
                    if not target or target["session_id"] != a.session:
                        continue
                    self._check(db, a, room, target["generation"])
                    if db.execute(
                        """SELECT 1 FROM rooms.outbox WHERE event=%s AND NOT completed
                        AND expires>%s""",
                        (event["event"], self.rooms.clock()),
                    ).fetchone():
                        result.append(
                            {
                                "event": event["event"],
                                "generation": target["generation"],
                            }
                        )
                if len(result) == 50:
                    break
        return result

    def receive(self, a, event, generation, operation, body=None, key=None):
        self._live(a)
        with self.rooms.db() as db:
            message = db.execute(
                """SELECT m.*,EXISTS(SELECT 1 FROM rooms.initiation i WHERE i.message_id=m.id) AS initiated FROM rooms.outbox o
                JOIN rooms.message m ON m.id=o.message_id JOIN rooms.room r ON r.id=m.room_id
                WHERE o.event=%s AND r.scope=%s AND m.recipient=%s""",
                (event, a.scope, a.name),
            ).fetchone()
            require(message)
            room = message["room_id"]
            r = self.rooms.access(db, a, room)
            require(
                not r["closed"]
                and message["seq"] >= max(r["first_seq"], r["floor"] + 1)
            )
            self._check(db, a, room, generation)
            now = self.rooms.clock()
            record = db.execute(
                "SELECT completed,expires FROM rooms.outbox WHERE event=%s FOR UPDATE",
                (event,),
            ).fetchone()
            require(record["expires"] > now)
            if (
                operation in ("auto-fetch", "auto-answer")
                or a.profile
                or message["initiated"]
            ):
                authorized(a, now, "respond", message["author"], r["kind"])
            if operation == "auto-fetch":
                # Withhold the prompt when no further response is permitted.
                # The atomic increment at write time is still authoritative.
                spent = db.execute(
                    "SELECT spent FROM rooms.reply_budget WHERE scope=%s AND grant_id=%s",
                    (a.scope, a.grant),
                ).fetchone()
                require(not spent or spent["spent"] < a.budget)
                operation = "fetch"
            if operation == "auto-answer":
                operation = "answer"
            if record["completed"] and operation != "answer":
                raise Refusal()
            if operation == "delivered":
                db.execute(
                    """INSERT INTO rooms.delivery VALUES(%s,%s,%s)
                    ON CONFLICT DO NOTHING""",
                    (event, generation, now),
                )
                db.execute(
                    """UPDATE rooms.outbox SET delivered=coalesce(delivered,%s),generation=%s
                    WHERE event=%s""",
                    (now, generation, event),
                )
                return {"delivered": True}
            if operation == "fetch":
                return {
                    k: message[k] for k in ("id", "author", "body", "parent", "room_id")
                }
            if operation == "ack":
                db.execute(
                    """UPDATE rooms.message SET acknowledged=coalesce(acknowledged,%s)
                    WHERE id=%s""",
                    (now, message["id"]),
                )
                return {"acknowledged": True}
            require(operation == "answer")
            answer = self.rooms._write(
                db, a, r, body, key, "answer", parent=message["id"]
            )
            db.execute(
                "UPDATE rooms.outbox SET completed=true WHERE event=%s", (event,)
            )
            return answer
