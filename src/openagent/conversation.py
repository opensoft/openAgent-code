"""Narrow agent initiation and receipt API. The identity resolver owns all grants."""

from .rooms import RETRY, bounded, opaque, require
from .tower import Refusal


def authorized(a, now, operation, peer, kind):
    require(a.session and a.grant and a.profile and a.budget > 0)
    require(a.proof_until > now and a.grant_until > now)
    require(operation in a.profile.operations and kind in a.profile.kinds)
    require(peer != a.name and peer in a.profile.peers)


def bound_sender(db, a, now):
    require(
        db.execute(
            """SELECT tower.bound_sender(%s,%s,%s,%s,%s,%s,%s) AS ok""",
            (a.scope, a.name, a.session, now, a.device, a.runtime, a.registration),
        ).fetchone()["ok"]
    )


def agent_membership(db, a, room, action, now):
    require(action in ("join", "accept", "decline", "leave"))
    authorized(a, now, "participate", room["owner_id"], room["kind"])
    bound_sender(db, a, now)


class Conversations:
    def __init__(self, rooms, enabled):
        self.rooms = rooms
        self.enabled = enabled

    def _existing(self, db, a, key):
        item = db.execute(
            """SELECT i.session_id,i.confirmed,m.id,m.room_id,m.seq,m.body,
                              m.recipient,m.created
             FROM rooms.initiation i JOIN rooms.message m ON m.id=i.message_id
             WHERE i.scope=%s AND i.author=%s AND i.retry_key=%s FOR UPDATE OF i""",
            (a.scope, a.name, key),
        ).fetchone()
        if item:
            require(item["session_id"] == a.session)
            room = self.rooms.access(db, a, item["room_id"])
            require(item["seq"] >= max(room["first_seq"], room["floor"] + 1))
            self.rooms.joined(db, item["room_id"], item["recipient"])
        return item

    def _admit(self, db, a, peer):
        require(self.enabled() and self.rooms.person(a, peer) == "agent")
        now = self.rooms.clock()
        authorized(a, now, "initiate", peer, "direct")
        bound_sender(db, a, now)
        return now

    def ask(self, a, recipient, body, key):
        bounded(key, 128)
        bounded(body)
        with self.rooms.db() as db:
            require(a.session)
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (key,))
            original = self._existing(db, a, key)
            now = self._admit(db, a, recipient)
            if original:
                if original["created"] + RETRY <= now:
                    raise Refusal("reconcile", 409)
                if (recipient, body) != (original["recipient"], original["body"]):
                    raise Refusal("conflict", 409)
                return {"id": original["id"], "key": key, "room": original["room_id"]}
            require(
                db.execute(
                    """INSERT INTO rooms.initiation_budget AS b VALUES (%s,%s,1)
                ON CONFLICT(scope,grant_id) DO UPDATE SET spent=b.spent+1
                WHERE b.spent<%s RETURNING spent""",
                    (a.scope, a.grant, a.budget),
                ).fetchone()
            )
            room = opaque()
            db.execute(
                """INSERT INTO rooms.room(id,scope,title,owner_id,kind)
                VALUES (%s,%s,'Direct question',%s,'direct')""",
                (room, a.scope, a.name),
            )
            db.execute(
                """INSERT INTO rooms.member(room_id,principal,state,first_seq)
                VALUES (%s,%s,'joined',1),(%s,%s,'joined',1)""",
                (room, a.name, room, recipient),
            )
            r = self.rooms.access(db, a, room)
            m = self.rooms._write(db, a, r, body, key, "question", recipient)
            db.execute(
                """INSERT INTO rooms.initiation(scope,author,retry_key,session_id,message_id)
                        VALUES (%s,%s,%s,%s,%s)""",
                (a.scope, a.name, key, a.session, m["id"]),
            )
            return {"id": m["id"], "key": key, "room": room}

    def outcome(self, a, key, confirm=None):
        bounded(key, 128)
        with self.rooms.db() as db:
            original = self._existing(db, a, key)
            require(original)
            now = self._admit(db, a, original["recipient"])
            answer = db.execute(
                """SELECT id,parent,author,body FROM rooms.message
                WHERE parent=%s AND author=%s AND kind='answer' AND room_id=%s""",
                (original["id"], original["recipient"], original["room_id"]),
            ).fetchone()
            confirmed = original["confirmed"]
            if confirm is not None:
                require(answer and confirm == answer["id"])
                confirmed = db.execute(
                    """UPDATE rooms.initiation SET confirmed=coalesce(confirmed,%s)
                    WHERE message_id=%s RETURNING confirmed""",
                    (now, original["id"]),
                ).fetchone()["confirmed"]
            state = db.execute(
                """SELECT delivered,expires FROM rooms.outbox WHERE message_id=%s""",
                (original["id"],),
            ).fetchone()
            return {
                "id": original["id"],
                "answer": answer,
                "confirmed": confirmed,
                "delivered": state["delivered"],
                "expired": not answer and state["expires"] <= now,
            }
