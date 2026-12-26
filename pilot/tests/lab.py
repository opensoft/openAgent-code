"""Synthetic operator inputs. This file is mounted only by the lab harness."""

import hashlib
import json
import secrets
import time
from pathlib import Path

from openagent_pilot.identity import Binding, fingerprint

LAB = Path("/lab")
SERVICE = LAB / "service"
ORIGIN = "http://127.0.0.1:8080"
API = {"X-API-Major": "1", "X-Authorization-Profile": "bound-v1"}
AGENTS = ("alpha", "beta", "gamma")
PEOPLE = ("human", *AGENTS)


def put(file, data):
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(file)


def make_plan():
    now = int(time.time())
    names = ("browser", "codex", "claude", "codex")
    members = [
        {
            "alias": name,
            "subject": "person-" + name,
            "client": "app-" + name,
            "runtime": kind,
            "device": "second" if name == "gamma" else "first",
            "instance": "dedicated-" + name,
            "enrollment": "enrollment-" + name,
            "session": "binding-" + name,
            "registration": "registration-" + name,
            "grant": "permit-" + name,
        }
        for name, kind in zip(PEOPLE, names, strict=True)
    ]
    return {
        "scope": "fixture",
        "revision": "lab-r1",
        "issuer": "https://issuer.invalid",
        "tenant": "isolated",
        "audience": "pilot-api",
        "start": now - 1,
        "end": now + 2400,
        "members": members,
    }


def project(plan, keys, enabled=True):
    now = int(time.time())
    state = {k: plan[k] for k in ("revision", "scope", "issuer", "tenant", "audience")}
    state.update(
        enabled=enabled,
        issued=now - 1,
        expires=now + 45,
        participants=[
            {
                "binding": b,
                "digest": hashlib.sha256(keys[b["alias"]].encode()).hexdigest(),
                "issued": now - 1,
                "expires": now + 40,
                "proof_until": now + 14,
                "consent": True,
                "communication_only": True,
            }
            for b in plan["members"]
        ],
    )
    return state


def stamp(plan, b):
    return fingerprint(plan["scope"], plan["revision"], Binding(**b))


def publish(plan, keys, requests, general, enabled=True):
    state = project(plan, keys, enabled)
    for row in state["participants"]:
        row["initiate"] = requests.get(row["binding"]["alias"])
    put(SERVICE / "projection.json", state)
    now = int(time.time())
    for b in plan["members"][1:]:
        name = b["alias"]
        put(
            LAB / name / "input" / "permit.json",
            {
                "enabled": enabled,
                "issued": now - 1,
                "expires": now + 40,
                "ticket": keys[name],
                "binding": stamp(plan, b),
                "general": general,
                "initiate": requests.get(name),
            },
        )


def prepare():
    plan = make_plan()
    keys = {n: secrets.token_urlsafe(32) for n in PEOPLE}
    put(LAB / "keys.json", keys)
    SERVICE.mkdir()
    put(SERVICE / "plan.json", plan)
    for member in plan["members"][1:]:
        name = member["alias"]
        folder = LAB / name / "input"
        folder.mkdir(parents=True, mode=0o700)
        (LAB / name / "state").mkdir(mode=0o700)
        put(
            folder / "endpoint.json",
            {
                "origin": ORIGIN,
                "member": member,
                "scope": plan["scope"],
                "revision": plan["revision"],
                "peers": [a for a in AGENTS if a != name],
                "tools_disabled": True,
            },
        )
    publish(plan, keys, {}, None, enabled=False)
    offline = LAB / "offline"
    offline.mkdir()
    for label, user in (
        ("migration", "postgres"),
        ("tower", "oa_tower"),
        ("rooms", "oa_rooms"),
    ):
        parent = offline if label == "migration" else SERVICE
        (parent / (label + ".dsn")).write_text(
            "host=127.0.0.1 dbname=openagent_test user=" + user
        )


if __name__ == "__main__":
    prepare()
