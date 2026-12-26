"""Resolve short-lived, opaque access tickets against independent operator decisions."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from openagent.tower import Actor, Profile

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,96}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Ticket = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43,96}$")]


class Record(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True
    )


class Binding(Record):
    alias: Name
    subject: Name
    client: Name
    device: Name
    enrollment: Name
    runtime: Literal["browser", "codex", "claude"]
    instance: Name
    registration: str = Field(min_length=1, max_length=128)
    session: Name
    grant: Name


def fingerprint(scope, revision, binding):
    data = json.dumps(
        [scope, revision, binding.model_dump()], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(data.encode()).hexdigest()


class Plan(Record):
    scope: Name
    revision: Name
    issuer: str = Field(min_length=1, max_length=255)
    tenant: Name
    audience: Name
    start: int
    end: int
    members: list[Binding] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def roster(self):
        if not 0 < self.end - self.start <= 2700:
            raise ValueError("invalid decision window")
        if sorted(m.runtime for m in self.members) != [
            "browser",
            "claude",
            "codex",
            "codex",
        ]:
            raise ValueError("invalid runtime set")
        for attr in ("alias", "subject", "session", "instance", "grant"):
            if len({getattr(m, attr) for m in self.members}) != 4:
                raise ValueError("ambiguous identity")
        browser = next(m for m in self.members if m.runtime == "browser")
        if {m.device for m in self.members if m.runtime == "claude"} != {
            browser.device
        }:
            raise ValueError("unexpected operator device")
        devices = {m.device for m in self.members if m.runtime == "codex"}
        if len(devices) != 2 or browser.device not in devices:
            raise ValueError("unexpected receiver pair")
        return self


Key = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class Intent(Record):
    peer: Name
    key: Key


@dataclass(frozen=True)
class Participant(Actor):
    initiate: Intent | None = None


class Attestation(Record):
    initiate: Intent | None = None
    binding: Binding
    digest: Digest
    issued: int
    expires: int
    proof_until: int
    consent: bool
    communication_only: bool


class Projection(Record):
    enabled: bool
    revision: Name
    scope: Name
    issuer: str
    tenant: Name
    audience: Name
    issued: int
    expires: int
    participants: list[Attestation] = Field(min_length=4, max_length=4)


def read_record(path: Path, cls):
    with path.open("rb") as stream:
        raw = stream.read(32769)
    if len(raw) > 32768:
        raise ValueError("oversized projection")
    return cls.model_validate_json(raw)


class Admission:
    """The gateway verifies upstream assertions. The service never parses an unverified JWT."""

    def __init__(self, plan_path, state_path, clock):
        self.plan = read_record(plan_path, Plan)
        self.plan_path, self.path, self.clock = plan_path, state_path, clock
        self.directory = {
            self.plan.scope: {
                m.alias: ("human" if m.runtime == "browser" else "agent")
                for m in self.plan.members
            }
        }

    def snapshot(self):
        p = self.plan
        now = self.clock()
        if not p.start <= now < p.end or read_record(self.plan_path, Plan) != p:
            return None
        state = read_record(self.path, Projection)
        if (
            not state.enabled
            or not state.issued <= now < state.expires <= state.issued + 60
        ):
            return None
        if any(
            getattr(p, key) != getattr(state, key)
            for key in ("issuer", "scope", "tenant", "audience", "revision")
        ):
            return None
        if sum(row.initiate is not None for row in state.participants) > 1:
            return None
        return self._roster(state, now)

    def _roster(self, state, now):
        p = self.plan
        result = {}
        aliases = set()
        for row in state.participants:
            b = row.binding
            if b not in p.members or row.digest in result or b.alias in aliases:
                return None
            if not (
                row.consent
                and row.communication_only
                and row.issued <= now < row.expires <= row.issued + 60
                and now < row.proof_until
            ):
                return None
            if row.initiate and (
                b.runtime == "browser"
                or row.initiate.peer == b.alias
                or self.directory[p.scope].get(row.initiate.peer) != "agent"
            ):
                return None
            aliases.add(b.alias)
            result[row.digest] = row
        return state.expires, result

    def active(self):
        try:
            return self.snapshot() is not None
        except (OSError, ValueError):
            return False

    def resolve(self, token):
        stamp, separator, token = token.rpartition(".")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43,96}", token):
            return None
        try:
            snap = self.snapshot()
        except (OSError, ValueError):
            return None
        if not snap:
            return None
        validity, rows = snap
        row = rows.get(hashlib.sha256(token.encode("ascii")).hexdigest())
        if not row:
            return None
        end = min(validity, row.proof_until, row.expires, self.plan.end)
        if self.clock() >= end:
            return None
        b = row.binding
        if b.runtime == "browser" and separator:
            return None
        if b.runtime != "browser" and stamp != fingerprint(
            self.plan.scope, self.plan.revision, b
        ):
            return None
        if b.runtime == "browser":
            return Actor(self.plan.scope, b.alias, operator=True)
        peers = frozenset(self.directory[self.plan.scope]) - {b.alias}
        return Participant(
            initiate=row.initiate,
            scope=self.plan.scope,
            name=b.alias,
            session=b.session,
            device=b.device,
            runtime=b.runtime,
            registration=b.registration,
            proof_until=end,
            grant=b.grant,
            budget=2,
            grant_until=end,
            profile=Profile(
                peers,
                frozenset({"participate", "respond", "initiate"}),
                frozenset({"general", "direct"}),
            ),
        )
