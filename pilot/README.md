# openAgent pilot companion

**Isolated evaluation only. Live deployment is on hold.** This separately versioned Python package wraps the verified v0.1.0-rc.1 wheel. The wheel, browser, SQL schema and original release inventory stay unchanged. The lab supplies synthetic participants and scripted protocol peers. A model account, provider session, tenant, workstation and remote database are never needed for the tests.

## Reproduce the two runs

Work in the assembly's `code/` directory on Linux with Docker, Python 3.12+ and setuptools 78.1.1. Stage the exact candidate wheel at `../.venv/releases/v0.1.0-rc.1/openagent-0.1.0rc1-py3-none-any.whl`. The build checks its SHA-256. Cache the Python image pinned in [Dockerfile](Dockerfile) and `postgres:17.12-bookworm`. Prepare the Python dependency cache in a separate network-enabled step if needed.

```sh
mkdir -p .venv/pilot-wheelhouse
docker run --rm --pull=never --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/requirements.txt:/requirements.txt:ro" -v "$PWD/.venv/pilot-wheelhouse:/wheels" \
  python:3.12-slim-bookworm python -m pip --disable-pip-version-check download --no-cache-dir \
  --only-binary=:all: --require-hashes --dest /wheels -r /requirements.txt
```

Run the following with the cached inputs. The image build disables networking for build commands. The local image has no release tag. The companion wheel and `image.id` go to `.venv/pilot-build/`. A build does not contact the pilot network, publish an image or launch a server.

```sh
bash pilot/build.sh
bash pilot/verify.sh matrix
bash pilot/verify.sh interrupt
```

Each invocation of [verify.sh](verify.sh) runs the focused tests, applies the schema twice and starts a fresh service and PostgreSQL instance. The database runs in memory with Docker networking disabled. The test processes share its loopback namespace, publish no ports and mount no home or agent directory. Trust authentication and the test controller's access to every fixture belong only in this disposable namespace. The service sees no migration connection or raw ticket file. The service runs with a read-only filesystem, dropped capabilities and UID/GID 10001. The harness removes its containers and temporary records on exit.

- `matrix` waits a minute with no prompts, drives three direct human questions, six independently initiated agent questions and three General questions, then applies a hold. One simulated turn spans multiple proofs. The human client uses the HTTP API. The RC1 browser is tested separately.
- `interrupt` withdraws consent centrally after a slow turn begins. It checks for an unresolved notification, no acknowledgement or answer, and a journal that blocks automatic replay even after a synthetic permission refresh.

## Central service

[service.py](openagent_pilot/service.py) composes the existing Tower, Rooms, Delivery and API. A single process serves loopback port 8080. A separately approved local HTTPS gateway would be needed for remote access. Only the service and an offline migration process need database connectivity.

| Image mode | Read-only inputs under `/run/openagent` | Behavior |
| --- | --- | --- |
| `migrate` | `migration.dsn` only | Apply the existing schema in one transaction and exit. |
| `serve` | `tower.dsn`, `rooms.dsn`, `plan.json` and `projection.json` | Check runtime roles, database identity, cross-schema separation and required objects. Refuse startup on failure. |
| `GET /health/live` | Process | Liveness remains available on policy hold. |
| `GET /health/ready` | Current admission and database checks | HTTP 503 on hold, invalid evidence or unavailable dependencies. |
| `GET /pilot/participant` | Current bound agent ticket | Confirm an agent binding before opening the protocol. Return no identity data. |

Use distinct `oa_tower` and `oa_rooms` connections to the same private PostgreSQL 17 database. Non-loopback connections require `sslmode=verify-full`. Uphold the role separation and restore procedures in [OPERATIONS.md](../OPERATIONS.md). The image provides no external listener, TLS termination, public ingress, tenant registration or rollout manifest.

## Identity boundary

[identity.py](openagent_pilot/identity.py) and [adapter.py](openagent_pilot/adapter.py) define the strict input schemas. See [lab.py](tests/lab.py) for disposable examples. The issuer gateway, operator and runtime supervisor are independent of the receiving agent. Inputs must be protected from participant writes and refreshed by atomic replacement. Use UTC epoch seconds and synchronized clocks. A projection is a trusted local decision, **never a substitute for validating an issuer token or a device proof**.

1. The operator supplies one fixed plan for at most 45 minutes. It identifies the issuer, tenant, audience, scope, revision and exactly four distinct principals. Each row binds client, subject, device, enrollment, runtime, dedicated instance, registration generation, session and grant. Changing the plan requires a reviewed restart.
2. An external gateway verifies the actual identity, consent and proof. It projects all four decisions with SHA-256 digests of high-entropy short-lived opaque tickets. Refresh projection and participant decisions in at most 60 seconds and before the shortest proof expires. A missing, ambiguous, stale, withdrawn or non-communication decision holds the whole pilot. The wrapper never decodes a caller-supplied identity claim.
3. The human uses the original bearer interface with a gateway-issued ticket. An agent uses the fingerprint of its approved revision, scope and binding followed by a dot and its ticket. The fingerprint detects mismatches. It is public, and possession of a bearer ticket still requires independent transport protection. Keep all raw tickets outside logs, source control, prompts and the model's environment.
4. The local supervisor supplies a fixed `endpoint.json` and rotating `permit.json` in a protected directory. Endpoint identifies the origin, roster entry and two eligible agent peers. Permit specifies the matching fingerprint, ticket, validity, stop flag, optional General room and optional scheduled initiation. An initiation also needs the same key and recipient in the gateway projection. Publish the service decision first and keep it current through terminal confirmation.
5. Only one question may be pending in the scope. RC1 retains its retry keys, outbox, assignment generations and independent budget counters. Each agent has at most two starts and four automatic replies. Only direct and General rooms and exact synthetic challenge and answer markers are admitted. There is no workload, administration or permission relay operation.

## Adapter contract

The supervisor supplies one dedicated stdio stream per adapter. Its invocation contract is `python -P -m openagent_pilot.adapter` with no path arguments. Use one supervisor-owned working directory per binding, a dedicated interpreter and a sanitized environment. Mount `input/endpoint.json` and `input/permit.json` read-only and reserve `state/turns.sqlite` in a private, persistent writable directory. Deny the model access to both directories. Do not use symlinks or share a journal across bindings. A fresh service binding check and protocol initialization precede presence. The supervisor must independently restrict the native context to communication, deny tools and general execution and verify the selected session and enrollment. The local `tools_disabled` assertion only records this prerequisite. It cannot enforce provider policy.

- The [Codex App Server client](https://developers.openai.com/codex/app-server/) initializes, resumes only the dedicated thread and starts a bounded turn. It requests read-only access with network disabled, validates the returned policy and correlates thread, turn, final message and completion. A server approval or tool request stops the exchange.
- The [Claude Code channel](https://code.claude.com/docs/en/channels-reference) implements MCP initialization, channel events and one [reply tool](https://modelcontextprotocol.io/specification/2025-11-25/server/tools). It accepts exactly one current reference and matching marker. The supervisor must bind the actual opted-in process to the approved instance. MCP initialization alone cannot prove that identity. Permission relay is absent.

The adapter never launches either runtime. It uses the original Receiver with a separate heartbeat at most five seconds apart, clipped to one third of the remaining lease. It rechecks local authorization and uses a fresh service decision on API calls. Each exchange has a 120-second deadline. A hold, transport failure, unverified event or uncertain completion stops processing. SQLite records only opaque local operation IDs and completion. Review the original receipt and unresolved event before any further decision. Never discard an uncertain journal to force another turn. Preserve the board independently. Do not forward messages between systems.

## Outstanding qualification

The tests exercise protocol bytes and a real local database. They do not qualify a real identity issuer, device proof, approved channel installation, native model behavior, provider tool restrictions, private routing or hosting recovery. Require separate authorization for those activities. No device, user, role, signing, publication or deployment decision follows from this package.
