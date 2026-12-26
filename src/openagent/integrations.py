"""Optional adapters. Grants and destination clients are supplied outside chat."""

from dataclasses import dataclass
from uuid import UUID

from .rooms import bounded, human, require


@dataclass(frozen=True)
class Approval:
    scope: str
    source: str
    revision: str
    destination: str
    text: str
    expires: int
    publication_id: UUID  # stable idempotency reference from the approval owner


class Handoffs:
    def __init__(self, rooms, board, approved, enabled):
        self.rooms, self.board, self.approved, self.enabled = (
            rooms,
            board,
            approved,
            enabled,
        )

    def lane(self, a, room):
        human(a)
        with self.rooms.db() as db:
            r = self.rooms.access(db, a, room)
            # A private reference is never safe in a broadly readable register.
            require(r["kind"] == "general" and not r["closed"])
            return {"conversation": room}

    def publish(self, a, source, revision, destination, text):
        human(a)
        bounded(text)
        with self.rooms.db() as db:
            r = self.rooms.access(db, a, source)
            require(self.enabled() and a.operator and r["owner_id"] == a.name)
            decision = self.approved(source, revision, destination)
            require(
                decision
                and self.rooms.clock() < decision.expires
                and decision
                == Approval(
                    a.scope,
                    source,
                    revision,
                    destination,
                    text,
                    decision.expires,
                    decision.publication_id,
                )
            )
            receipt = db.execute(
                """SELECT body,receipt FROM rooms.publication
                WHERE source_id=%s AND revision=%s AND destination=%s""",
                (source, revision, destination),
            ).fetchone()
            if receipt:
                require(receipt["body"] == text)
                return receipt["receipt"]
            # The receiving adapter must honor this key even after response loss.
            token = self.board.publish_once(
                decision.publication_id.hex, destination, text
            )
            db.execute(
                "INSERT INTO rooms.publication VALUES(%s,%s,%s,%s,%s)",
                (source, revision, destination, text, token),
            )
            return token
