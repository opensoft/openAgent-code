"""Rooms owns audience decisions, the message ledger and its transactional outbox."""

from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from .tower import Refusal

RETRY = 3600
NOTICE = 300


def opaque():
    return uuid4().hex


def require(condition):
    if not condition:
        raise Refusal()


def human(a):
    require(not a.session)


def bounded(value, size=2000):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > size
        or "\x00" in value
    ):
        raise Refusal("invalid", 422)
    return value


class Rooms:
    def __init__(self, dsn, tower, directory):
        self.dsn, self.tower, self.directory = dsn, tower, directory
        self.clock = tower.clock

    def db(self):
        return psycopg.connect(self.dsn, row_factory=dict_row)

    def person(self, a, name):
        require(name in self.directory.get(a.scope, {}))
        return self.directory[a.scope][name]

    @staticmethod
    def lock(db, a, room):
        # Lock the room first for every membership, write and disclosure decision.
        row = db.execute(
            "SELECT * FROM rooms.room WHERE id=%s AND scope=%s FOR UPDATE",
            (room, a.scope),
        ).fetchone()
        require(row)
        return row

    @staticmethod
    def joined(db, room, name):
        row = db.execute(
            """SELECT first_seq,cursor FROM rooms.member WHERE room_id=%s
            AND principal=%s AND state='joined'""",
            (room, name),
        ).fetchone()
        require(row)
        return row

    def access(self, db, a, room):
        r = self.lock(db, a, room)
        return r | self.joined(db, room, a.name)

    def create(self, a, title, kind, peer=None, parent=None):
        human(a)
        bounded(title, 96)
        require(kind in {"general", "open", "private", "direct"})
        require((kind == "direct") == bool(peer))
        require(kind != "general" or a.operator)
        if peer is not None:
            self.person(a, peer)
            require(peer != a.name)
        with self.db() as db:
            if parent:
                require(kind == "private")
                self.access(db, a, parent)
            rid = opaque()
            if not db.execute(
                """INSERT INTO rooms.room (id,scope,title,kind,owner_id,parent)
                VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                (rid, a.scope, title, kind, a.name, parent),
            ).fetchone():
                raise Refusal("conflict", 409)
            for who in (a.name, peer):
                if who:
                    db.execute(
                        """INSERT INTO rooms.member(room_id,principal,state,first_seq)
                        VALUES (%s,%s,'joined',1)""",
                        (rid, who),
                    )
            return rid

    def list_rooms(self, a):
        human(a)
        with self.db() as db:
            return db.execute(
                """SELECT id,title,kind,closed,m.state,
                CASE WHEN kind='direct' AND m.state='joined' THEN
                (SELECT principal FROM rooms.member x WHERE x.room_id=r.id
                    AND x.principal<>m.principal AND x.state='joined') END AS peer
                FROM rooms.room r
                LEFT JOIN rooms.member m ON r.id=m.room_id AND m.principal=%s
                WHERE scope=%s AND (m.state='joined' OR
                (m.state='invited' AND invite_until>%s) OR
                (kind IN ('open','general') AND NOT closed AND m.state IS DISTINCT FROM 'revoked'))
                ORDER BY title,id""",
                (a.name, a.scope, self.clock()),
            ).fetchall()

    def members(self, a, room):
        human(a)
        with self.db() as db:
            r = self.access(db, a, room)
            rows = db.execute(
                """SELECT principal FROM rooms.member
                 WHERE room_id=%s AND state='joined' ORDER BY principal""",
                (room,),
            ).fetchall()
            return {
                "owner": r["owner_id"] == a.name,
                "members": [i["principal"] for i in rows],
            }

    def membership(self, a, room, action, target=None):
        with self.db() as db:
            r = self.lock(db, a, room)
            if a.session:
                from .conversation import agent_membership

                agent_membership(db, a, r, action, self.clock())
            owner = r["owner_id"] == a.name
            if action in ("archive", "invite", "revoke"):
                require(owner)
                self.joined(db, room, a.name)
            if action == "archive":
                db.execute("UPDATE rooms.room SET closed=true WHERE id=%s", (room,))
                return
            if action in ("invite", "revoke"):
                require(target and target != a.name)
                self.person(a, target)
                if action == "invite":
                    require(not r["closed"] and r["kind"] != "direct")
                    db.execute(
                        """INSERT INTO rooms.member AS m
                        (room_id,principal,state,first_seq,invite_until)
                        VALUES (%s,%s,'invited',%s,%s)
                        ON CONFLICT(room_id,principal) DO UPDATE SET state='invited',
                        first_seq=excluded.first_seq,invite_until=excluded.invite_until,cursor=0
                        WHERE m.state NOT IN ('joined','invited') OR m.invite_until<=%s""",
                        (
                            room,
                            target,
                            r["counter"] + 1,
                            self.clock() + NOTICE,
                            self.clock(),
                        ),
                    )
                    return
                require(
                    db.execute(
                        """UPDATE rooms.member SET state='revoked'
                    WHERE room_id=%s AND principal=%s""",
                        (room, target),
                    ).rowcount
                )
                return
            if action == "join":
                require(r["kind"] in ("general", "open") and not r["closed"])
                require(
                    db.execute(
                        """INSERT INTO rooms.member AS m(room_id,principal,state,first_seq)
                    VALUES (%s,%s,'joined',%s) ON CONFLICT(room_id,principal) DO UPDATE
                    SET state='joined',first_seq=excluded.first_seq,cursor=0
                    WHERE m.state IN ('left','declined')""",
                        (room, a.name, r["counter"] + 1),
                    ).rowcount
                )
                return
            if action == "leave":
                require(not owner)
                self.joined(db, room, a.name)
                db.execute(
                    "UPDATE rooms.member SET state='left' WHERE room_id=%s AND principal=%s",
                    (room, a.name),
                )
                return
            require(action in ("accept", "decline") and not r["closed"])
            require(
                db.execute(
                    """UPDATE rooms.member SET state=%s,first_seq=%s,invite_until=NULL
                WHERE room_id=%s AND principal=%s AND state='invited' AND invite_until>%s""",
                    (
                        "joined" if action == "accept" else "declined",
                        r["counter"] + 1,
                        room,
                        a.name,
                        self.clock(),
                    ),
                ).rowcount
            )

    def choose(self, a, room, recipient, session):
        human(a)
        with self.db() as db:
            r = self.access(db, a, room)
            require(a.operator and not r["closed"] and a.name == r["owner_id"])
            self.joined(db, room, recipient)
            require(self.person(a, recipient) == "agent")
            return self.tower.route(a.scope, room, recipient, session)

    def _write(self, db, a, r, body, key, kind, recipient=None, parent=None):
        require(not r["closed"])
        bounded(body)
        bounded(key, 128)
        now = self.clock()
        rid = r["id"]
        if kind == "answer":
            require(a.grant and a.grant_until > now and a.budget > 0)
        prior = db.execute(
            """SELECT id,seq,body,recipient,parent,kind,created FROM rooms.message
            WHERE room_id=%s AND author=%s AND retry_key=%s""",
            (rid, a.name, key),
        ).fetchone()
        if prior:
            require(prior["seq"] >= max(r["first_seq"], r["floor"] + 1))
            if prior["created"] + RETRY <= now:
                raise Refusal("reconcile", 409)
            if (prior["body"], prior["recipient"], prior["parent"], prior["kind"]) != (
                body,
                recipient,
                parent,
                kind,
            ):
                raise Refusal("conflict", 409)
            return {
                "id": prior["id"],
                "seq": prior["seq"],
                "key": key,
                "room": rid,
                "parent": parent,
            }
        if kind == "answer":
            if db.execute(
                "SELECT 1 FROM rooms.message WHERE parent=%s AND author=%s AND kind='answer'",
                (parent, a.name),
            ).fetchone():
                raise Refusal("answered", 409)
            require(
                db.execute(
                    """INSERT INTO rooms.reply_budget AS b VALUES (%s,%s,1)
                ON CONFLICT(scope,grant_id) DO UPDATE SET spent=b.spent+1
                WHERE b.spent<%s RETURNING spent""",
                    (a.scope, a.grant, a.budget),
                ).fetchone()
            )
        seq = r["counter"] + 1
        mid = opaque()
        db.execute("UPDATE rooms.room SET counter=%s WHERE id=%s", (seq, rid))
        db.execute(
            """INSERT INTO rooms.message
            (id,room_id,seq,author,body,recipient,parent,kind,retry_key,created)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (mid, rid, seq, a.name, body, recipient, parent, kind, key, now),
        )
        if kind == "question":
            db.execute(
                "INSERT INTO rooms.outbox(event,message_id,expires) VALUES (%s,%s,%s)",
                (opaque(), mid, now + NOTICE),
            )
        return {"id": mid, "seq": seq, "key": key, "room": rid, "parent": parent}

    def post(self, a, room, body, key, recipient=None, parent=None):
        human(a)
        with self.db() as db:
            r = self.access(db, a, room)
            if recipient is not None:
                require(self.person(a, recipient) == "agent" and recipient != a.name)
                self.joined(db, room, recipient)
            if parent:
                require(
                    db.execute(
                        """SELECT 1 FROM rooms.message WHERE id=%s AND room_id=%s
                    AND seq>=%s""",
                        (parent, room, max(r["first_seq"], r["floor"] + 1)),
                    ).fetchone()
                )
            return self._write(
                db,
                a,
                r,
                body,
                key,
                "question" if recipient else "note",
                recipient,
                parent,
            )

    def receipt(self, a, room, key):
        human(a)
        with self.db() as db:
            r = self.access(db, a, room)
            result = db.execute(
                """SELECT m.id,m.seq,m.parent,m.created AS accepted,o.delivered,
                m.acknowledged,reply.id AS answer,reply.author AS responder,
                (o.expires<=%s AND NOT o.completed) AS expired
                FROM rooms.message m LEFT JOIN rooms.outbox o ON o.message_id=m.id
                LEFT JOIN rooms.message reply ON reply.parent=m.id AND reply.kind='answer'
                WHERE m.room_id=%s AND m.retry_key=%s AND m.author=%s AND m.seq>=%s""",
                (self.clock(), room, key, a.name, max(r["first_seq"], r["floor"] + 1)),
            ).fetchone()
            require(result)
            return result

    def history(self, a, room, after=None, query="", limit=30):
        human(a)
        require(1 <= limit <= 50 and len(query) <= 120)
        with self.db() as db:
            r = self.access(db, a, room)
            start = max(r["first_seq"] - 1, r["floor"])
            if after:
                cursor = db.execute(
                    """SELECT seq FROM rooms.message
                    WHERE room_id=%s AND id=%s AND seq>%s""",
                    (room, after, start),
                ).fetchone()
                if not cursor:
                    raise Refusal("resync", 409)
                start = cursor["seq"]
            page = db.execute(
                """SELECT id,seq,author,body,kind,parent,created FROM rooms.message
                WHERE room_id=%s AND seq>%s AND strpos(lower(body),lower(%s))>0
                ORDER BY seq LIMIT %s""",
                (room, start, query, limit),
            ).fetchall()
            return {"items": page, "next": page[-1]["id"] if page else after}

    def confirm(self, a, room, mid):
        human(a)
        with self.db() as db:
            r = self.access(db, a, room)
            require(
                db.execute(
                    """UPDATE rooms.member b SET cursor=greatest(b.cursor,m.seq)
                FROM rooms.message m WHERE b.room_id=m.room_id AND b.principal=%s
                AND m.room_id=%s AND m.id=%s AND m.seq>=%s""",
                    (a.name, room, mid, max(r["first_seq"], r["floor"] + 1)),
                ).rowcount
            )
