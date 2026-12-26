"""Local discovery uses AgentTower's client. Admission comes from the operator."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row


class Refusal(Exception):
    def __init__(self, reason="unavailable", status=404):
        self.reason, self.status = reason, status
        super().__init__(reason)


@dataclass(frozen=True)
class Profile:
    peers: frozenset[str]
    operations: frozenset[str]
    kinds: frozenset[str]


@dataclass(frozen=True)
class Actor:
    # Resolved by a trusted identity provider, never accepted as request fields.
    scope: str
    name: str
    session: str = ""
    device: str = ""
    runtime: str = ""
    registration: str = ""
    proof_until: int = 0
    grant: str = ""
    budget: int = 0
    grant_until: int = 0
    operator: bool = False
    profile: Profile | None = None


def discover(socket: Path, allowed: dict[str, Actor]) -> list[Actor]:
    """Only project pre-approved active registrations. Local metadata stays local."""
    from agenttower.agents.identifiers import validate_agent_id_shape
    from agenttower.socket_api.client import send_request

    result = send_request(socket, "list_agents", {"active_only": True})
    admitted = []
    seen = set()
    for row in result["agents"]:
        key = validate_agent_id_shape(row["agent_id"])
        if key in seen:
            raise Refusal()
        seen.add(key)
        expected = allowed.get(key)
        if (
            expected
            and row["active"] is True
            and expected.session
            and row["capability"] == expected.runtime
            and expected.device
            and row["last_registered_at"] == expected.registration
        ):
            admitted.append(expected)
    return admitted


class Tower:
    def __init__(self, dsn: str, clock: Callable[[], int]):
        self.dsn, self.clock = dsn, clock

    def db(self):
        return connect(self.dsn, row_factory=dict_row)

    def renew(self, a: Actor):
        now = self.clock()
        if (
            not all((a.session, a.device, a.runtime, a.registration))
            or a.proof_until <= now
        ):
            raise Refusal()
        with self.db() as db:
            row = db.execute(
                """
                INSERT INTO tower.presence AS old
                  (scope,principal,session_id,device,runtime,registration,until_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(scope,session_id) DO UPDATE SET until_at=excluded.until_at
                WHERE NOT old.withdrawn AND old.until_at>%s AND
                  (old.principal,old.device,old.runtime,old.registration)=
                  (excluded.principal,excluded.device,excluded.runtime,excluded.registration)
                RETURNING until_at""",
                (
                    a.scope,
                    a.name,
                    a.session,
                    a.device,
                    a.runtime,
                    a.registration,
                    min(now + 60, a.proof_until),
                    now,
                ),
            ).fetchone()
            if not row:
                raise Refusal()
            return row

    def withdraw(self, a: Actor):
        with self.db() as db:
            if not db.execute(
                """UPDATE tower.presence SET withdrawn=true
                WHERE scope=%s AND principal=%s AND session_id=%s AND device=%s
                AND registration=%s AND runtime=%s""",
                (a.scope, a.name, a.session, a.device, a.registration, a.runtime),
            ).rowcount:
                raise Refusal()

    def active(self, a: Actor):
        with self.db() as db:
            return bool(
                db.execute(
                    """SELECT 1 FROM tower.presence
                WHERE scope=%s AND principal=%s AND session_id=%s AND device=%s
                AND registration=%s AND runtime=%s AND until_at>%s AND NOT withdrawn""",
                    (
                        a.scope,
                        a.name,
                        a.session,
                        a.device,
                        a.registration,
                        a.runtime,
                        self.clock(),
                    ),
                ).fetchone()
            )

    def candidates(self, scope, principal):
        with self.db() as db:
            return db.execute(
                """SELECT session_id,runtime FROM tower.presence
                WHERE scope=%s AND principal=%s AND NOT withdrawn AND until_at>%s
                ORDER BY session_id""",
                (scope, principal, self.clock()),
            ).fetchall()

    def route(self, scope, conversation, principal, selected=None):
        """Serialize first assignment and takeover, including the absent-row case."""
        key = (scope, conversation, principal)
        with self.db() as db:
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (conversation,)
            )
            current = db.execute(
                """SELECT session_id,generation FROM tower.assignment
                WHERE scope=%s AND conversation=%s AND principal=%s FOR UPDATE""",
                key,
            ).fetchone()
            live = {
                r["session_id"]
                for r in db.execute(
                    """SELECT session_id FROM tower.presence
                WHERE scope=%s AND principal=%s AND NOT withdrawn AND until_at>%s FOR SHARE""",
                    (scope, principal, self.clock()),
                )
            }
            if selected is None:
                if current and current["session_id"] in live:
                    return current
                if len(live) != 1:
                    return None
                selected = next(iter(live))
            if selected not in live:
                raise Refusal()
            if current and current["session_id"] == selected:
                return current
            return db.execute(
                """INSERT INTO tower.assignment AS a
                (scope,conversation,principal,session_id,generation) VALUES (%s,%s,%s,%s,1)
                ON CONFLICT(scope,conversation,principal) DO UPDATE
                SET session_id=excluded.session_id,generation=a.generation+1
                RETURNING session_id,generation""",
                (*key, selected),
            ).fetchone()
