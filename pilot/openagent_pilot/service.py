"""ASGI composition with an independent hold and two restricted database connections."""

import re
import time
from dataclasses import replace
from pathlib import Path

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from openagent.api import create_app
from openagent.delivery import Delivery
from openagent.rooms import Rooms, require
from openagent.tower import Refusal, Tower

from .identity import Admission

ROOT = Path("/run/openagent")
MARKER = re.compile(r"pilot-[a-f0-9]{32}")


def epoch():
    return int(time.time())


def dsn(root, role):
    value = (root / (role + ".dsn")).read_text().strip()
    options = psycopg.conninfo.conninfo_to_dict(value)
    if not options.get("host") or not options.get("dbname") or not options.get("user"):
        raise ValueError("missing database or principal")
    if (
        options.get("host") not in ("127.0.0.1", "::1")
        and options.get("sslmode") != "verify-full"
    ):
        raise ValueError("database transport verification required")
    if options.get("hostaddr") or options.get("service"):
        raise ValueError("unapproved database indirection")
    return psycopg.conninfo.make_conninfo(value, connect_timeout=3)


class PilotRooms(Rooms):
    def create(self, a, title, kind, peer=None, parent=None):
        require(kind in ("direct", "general") and parent is None)
        if kind == "direct":
            require(self.person(a, peer) == "agent")
        return super().create(a, title, kind, peer, parent)

    @staticmethod
    def _one_pending(db, a, room, key):
        # Serialize across rooms too. Keep the original RC1 retry key usable.
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,2))", (a.scope,))
        pending = db.execute(
            """
            SELECT 1 FROM rooms.outbox o
            JOIN rooms.message m ON m.id=o.message_id
            JOIN rooms.room r ON m.room_id=r.id
            LEFT JOIN rooms.initiation i ON i.message_id=m.id
            WHERE r.scope=%s AND (NOT o.completed OR
                (i.message_id IS NOT NULL AND i.confirmed IS NULL))
            AND (m.room_id,m.author,m.retry_key)<>(%s,%s,%s) LIMIT 1""",
            (a.scope, room, a.name, key),
        ).fetchone()
        if pending:
            raise Refusal("reconcile", 409)

    def _write(self, db, a, r, body, key, kind, recipient=None, parent=None):
        require(r["kind"] in ("direct", "general") and isinstance(body, str))
        if kind == "question":
            require(MARKER.fullmatch(body) and not parent)
            self._one_pending(db, a, r["id"], key)
            if a.session:
                require(
                    a.initiate
                    and a.initiate.peer == recipient
                    and a.initiate.key == key
                    and body == "pilot-" + key
                )
        elif kind == "answer":
            q = db.execute(
                "SELECT body FROM rooms.message WHERE id=%s AND room_id=%s AND kind='question'",
                (parent, r["id"]),
            ).fetchone()
            require(
                q
                and MARKER.fullmatch(q["body"])
                and body == "received-" + q["body"][6:]
            )
        else:
            raise Refusal()
        return super()._write(db, a, r, body, key, kind, recipient, parent)


class PilotDelivery(Delivery):
    def receive(self, a, event, generation, operation, body=None, key=None):
        require(operation in {"delivered", "ack", "auto-fetch", "auto-answer"})
        return super().receive(
            replace(a, budget=4), event, generation, operation, body, key
        )


def ready(tower, rooms):
    identity = """SELECT current_user AS role,current_database() AS db,
                   inet_server_addr() AS addr,inet_server_port() AS port,
                   NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
                   AND NOT has_schema_privilege('tower','CREATE')
                   AND NOT has_schema_privilege('rooms','CREATE') AND """
    tail = " AS schema_ok FROM pg_roles WHERE rolname=current_user"
    try:
        with tower.db() as first, rooms.db() as second:
            left = first.execute(
                identity
                + """
                    has_table_privilege('tower.presence','UPDATE') AND
                    has_table_privilege('tower.assignment','INSERT') AND
                    NOT has_schema_privilege('rooms','USAGE')"""
                + tail
            ).fetchone()
            right = second.execute(
                identity
                + """
                    has_table_privilege('rooms.initiation','INSERT') AND
                    has_table_privilege('rooms.outbox','UPDATE') AND
                    NOT has_table_privilege('tower.presence','SELECT') AND
                    has_function_privilege('tower.bound_sender(text,text,text,bigint,text,text,text)','EXECUTE') AND
                    has_function_privilege('tower.current_receiver(text,text,text,text,bigint,bigint,text,text,text)','EXECUTE')"""
                + tail
            ).fetchone()
            return bool(
                left
                and right
                and left.pop("role") == "oa_tower"
                and right.pop("role") == "oa_rooms"
                and left.pop("schema_ok")
                and right.pop("schema_ok")
                and left == right
            )
    except psycopg.Error:
        return False


def create(root=ROOT, clock=epoch):
    access = Admission(root / "plan.json", root / "projection.json", clock)
    tower = Tower(dsn(root, "tower"), clock)
    rooms = PilotRooms(dsn(root, "rooms"), tower, access.directory)
    if not ready(tower, rooms):
        raise ValueError("pilot database prerequisites unavailable")
    dispatch = PilotDelivery(rooms, access.active)
    app = FastAPI(docs_url=None, openapi_url=None, redoc_url=None)

    @app.middleware("http")
    async def hold(request: Request, call_next):
        if request.url.path != "/health/live" and not await run_in_threadpool(
            access.active
        ):
            return JSONResponse({"state": "hold"}, status_code=503)
        if len(request.headers.getlist("authorization")) > 1:
            return JSONResponse({"state": "refused"}, status_code=401)
        return await call_next(request)

    @app.get("/pilot/participant")
    def participant(request: Request):
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        actor = access.resolve(token) if scheme == "Bearer" else None
        if not actor or not actor.session:
            return JSONResponse({"state": "refused"}, status_code=401)
        return JSONResponse({"state": "bound"}, headers={"cache-control": "no-store"})

    @app.get("/health/live")
    def live():
        return {"state": "alive"}

    @app.get("/health/ready")
    def readiness():
        if not ready(tower, rooms):
            return JSONResponse({"state": "unavailable"}, status_code=503)
        return {"state": "ready"}

    app.mount("/", create_app(rooms, dispatch, access.resolve))
    return app


def migrate(root=ROOT):
    from importlib.resources import files

    sql = files("openagent").joinpath("schema.sql").read_text()
    with psycopg.connect(dsn(root, "migration")) as db:
        db.execute(sql)


def main():
    import sys

    import uvicorn

    if sys.argv[1:] == ["migrate"]:
        migrate()
    elif sys.argv[1:] == ["serve"]:
        app = create()
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=8080,
            access_log=False,
            proxy_headers=False,
            log_level="warning",
        )
    else:
        raise SystemExit("Expected serve or migrate")


if __name__ == "__main__":
    main()
