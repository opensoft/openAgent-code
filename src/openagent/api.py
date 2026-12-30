"""Application factory. No default identity, grant, endpoint or credentials."""

from pathlib import Path

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .conversation import Conversations
from .rooms import human, require
from .tower import Refusal


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Create(Payload):
    title: str
    kind: str
    peer: str | None = None
    parent: str | None = None


class Change(Payload):
    action: str
    target: str | None = None


class Post(Payload):
    body: str
    key: str
    recipient: str | None = None
    parent: str | None = None


class Select(Payload):
    session: str
    recipient: str


class Question(Payload):
    recipient: str
    body: str
    key: str


class Outcome(Payload):
    key: str
    confirm: str | None = None


class Event(Payload):
    event: str
    generation: int = Field(ge=1, le=2**63 - 1)
    body: str | None = None
    key: str | None = None


INTERFACES = {
    "tower": {
        "major": 1,
        "auth": "bound-v1",
        "operations": ["discover", "renew", "withdraw", "select", "poll", "delivered"],
        "lease_seconds": 60,
    },
    "rooms": {
        "major": 1,
        "auth": "bound-v1",
        "operations": [
            "list",
            "create",
            "membership",
            "post",
            "history",
            "receipt",
            "confirm",
            "fetch",
            "ack",
            "answer",
            "ask",
            "outcome",
            "auto-fetch",
            "auto-answer",
            "participants",
        ],
        "page": 50,
        "characters": 2000,
        "retry_seconds": 3600,
        "notification_seconds": 300,
    },
}


def bearer(request):
    """Return the only token. A gateway may have checked a different line."""
    lines = request.headers.getlist("authorization")
    if len(lines) != 1:
        return None
    scheme, _, token = lines[0].partition(" ")
    return token if scheme == "Bearer" else None


def create_app(rooms, delivery, resolve):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    tower = rooms.tower
    conversations = Conversations(rooms, delivery.enabled)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            name = request.url.path.split("/")[2]
            # Read every header line. A repeated version or profile is ambiguous.
            major = request.headers.getlist("x-api-major")
            semantics = request.headers.getlist("x-authorization-profile")
            required = ",".join(request.headers.getlist("x-require")).split(",")
            required = set(filter(None, map(str.strip, required)))
            desc = INTERFACES.get(name)
            if (
                not desc
                or major != [str(desc["major"])]
                or semantics != [desc["auth"]]
                or not required.issubset(desc["operations"])
            ):
                return JSONResponse({"error": "incompatible"}, status_code=409)
        response = await call_next(request)
        response.headers["cache-control"] = "no-store"
        response.headers["content-security-policy"] = (
            "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        response.headers["referrer-policy"] = "no-referrer"
        return response

    def actor(request: Request):
        token = bearer(request)
        a = resolve(token) if token else None
        if not a:
            raise Refusal("sign_in", 401)
        expected = rooms.person(a, a.name)
        require(
            (expected == "agent" and a.session)
            or (expected == "human" and not a.session)
        )
        return a

    identity = Depends(actor)

    @app.exception_handler(Refusal)
    async def refusal(_, error):
        return JSONResponse({"error": error.reason}, status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_, error):
        return JSONResponse({"error": "invalid"}, status_code=422)

    @app.exception_handler(psycopg.Error)
    async def unavailable(_, error):
        return JSONResponse({"error": "unavailable_reconcile"}, status_code=503)

    @app.get("/capabilities")
    def capabilities():
        return INTERFACES

    @app.get("/api/tower/discover")
    def discover(a=identity):
        human(a)
        return [
            {"name": name, "sessions": tower.candidates(a.scope, name)}
            for name, kind in rooms.directory[a.scope].items()
            if kind == "agent"
        ]

    @app.post("/api/tower/renew")
    def renew(a=identity):
        return tower.renew(a)

    @app.post("/api/tower/withdraw")
    def withdraw(a=identity):
        return tower.withdraw(a)

    @app.post("/api/tower/select/{room}")
    def select(room: str, choice: Select, a=identity):
        return rooms.choose(a, room, choice.recipient, choice.session)

    @app.get("/api/tower/poll")
    def poll(after: str = "", a=identity):
        return delivery.poll(a, after)

    @app.post("/api/tower/delivered")
    def delivered(data: Event, a=identity):
        return delivery.receive(a, data.event, data.generation, "delivered")

    @app.post("/api/rooms/events/{operation}")
    def receive(operation: str, data: Event, a=identity):
        require(operation in ("ack", "answer", "fetch", "auto-fetch", "auto-answer"))
        return delivery.receive(
            a, data.event, data.generation, operation, data.body, data.key
        )

    @app.post("/api/rooms/ask")
    def ask(data: Question, a=identity):
        return conversations.ask(a, **data.model_dump())

    @app.post("/api/rooms/outcome")
    def outcome(data: Outcome, a=identity):
        return conversations.outcome(a, **data.model_dump())

    @app.get("/api/rooms/participants")
    def participants(a=identity):
        human(a)
        return {
            "name": a.name,
            "operator": a.operator,
            "people": [
                n
                for n, k in rooms.directory[a.scope].items()
                if k == "human" and n != a.name
            ],
        }

    @app.get("/api/rooms/{room}/members")
    def members(room: str, a=identity):
        return rooms.members(a, room)

    @app.get("/api/rooms")
    def listing(a=identity):
        return rooms.list_rooms(a)

    @app.post("/api/rooms")
    def create(data: Create, a=identity):
        return {"room": rooms.create(a, **data.model_dump())}

    @app.post("/api/rooms/{room}/membership")
    def membership(room: str, data: Change, a=identity):
        return rooms.membership(a, room, **data.model_dump())

    @app.post("/api/rooms/{room}/messages")
    def post(room: str, data: Post, a=identity):
        return rooms.post(a, room, **data.model_dump())

    @app.get("/api/rooms/{room}/messages")
    def page(
        room: str,
        after: str | None = None,
        query: str = "",
        limit: int = 30,
        a=identity,
    ):
        return rooms.history(a, room, after, query, limit)

    @app.post("/api/rooms/{room}/confirm/{mid}")
    def confirm(room: str, mid: str, a=identity):
        return rooms.confirm(a, room, mid)

    @app.get("/api/rooms/{room}/receipt/{key}")
    def receipt(room: str, key: str, a=identity):
        return rooms.receipt(a, room, key)

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "web", html=True))
    return app
