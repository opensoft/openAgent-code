# openAgent · isolated communication

[Feature 003 pilot companion](pilot/README.md) packages the existing RC1 wheel and tests two native protocols with synthetic peers. Live deployment remains on hold.

A browser can send a question to a selected agent session. An independent Python client receives a reference, fetches the authorized message and submits an attributed reply. The service records acceptance, delivery, acknowledgement and answer separately.

[Project assembly](https://github.com/opensoft/openAgent) · [Architecture](https://github.com/opensoft/openAgent-spec/blob/main/docs/architecture.md) · [Acceptance scenarios](https://github.com/opensoft/openAgent-spec/blob/main/openspec/changes/establish-openagent-architecture/specs/collaboration-service/spec.md)

## Feature 002 operational MVP

See the [operational guide](OPERATIONS.md) for agent initiation, approved idle responses, room membership and terminal acknowledgement. The browser supports General, direct and private conversations, invitations, revocation, threaded replies, search and automatic refresh.

## Run the isolated suite

Use Linux x86-64, Docker, Bash, Git and npm. Use a local checkout of [AgentTower at the tested revision](https://github.com/opensoft/AgentTower/tree/8a27d21613fc127681d4c5aa2c5b063618276545). The adapter imports its Python client and the tests instantiate its registry, agent service and local socket server. The checkout is mounted read-only. No live daemon, agent account, user profile, board or hosted database participates.

Run from this repository or the assembly's `code/` directory. Set `AGENTTOWER_SRC` to the absolute path of that checkout's `src/` directory. The runner refuses a checkout at any other commit, or one with modified tracked files. Dependency preparation needs network access. The suite runs with a separate network namespace containing only loopback.

```sh
export AGENTTOWER_SRC=/absolute/path/to/AgentTower/src
docker pull postgres:17.12-bookworm
docker pull python:3.12-slim-bookworm
docker pull mcr.microsoft.com/playwright:v1.62.0-noble
tests/prepare.sh
tests/run.sh
```

The preparation step installs the [locked Python wheels](requirements.txt) and [browser driver](tests/package-lock.json) under `.venv/`. The [runner](tests/run.sh) creates a disposable PostgreSQL cluster on a memory filesystem, starts the tests in that network namespace, then dumps and restores a synthetic database before removing the cluster. It publishes no ports. The database accepts local fixture connections without passwords inside this namespace. Keep this setting confined to the test runner.

## Release candidate v0.1.0-rc.1

The Python version is `0.1.0rc1`. The wheel contains the service factory, browser, database schema and independent client. Provide the external AgentTower source, directory, identity resolver and policy described in [OPERATIONS.md](OPERATIONS.md). Installing the wheel starts no service. Use the wheel from the verified release assets. Avoid installing a similarly named package from a public index.

To test an unpacked candidate, prepare the dependencies as above, then use an empty staging directory. Substitute the absolute path to the verified wheel.

```sh
wheel=/absolute/path/to/openagent-0.1.0rc1-py3-none-any.whl
stage=$(mktemp -d "$PWD/.venv/candidate.XXXXXX")
python3 -m pip install --no-index --no-deps --no-compile --target "$stage" "$wheel"
OPENAGENT_TEST_SRC="$stage" tests/run.sh
```

The runner mounts this directory in place of `src/`. It exercises the installed files including SQL, JavaScript, CSS and HTML. Use the prepared, locked CPython 3.12 Linux x86-64 dependencies in the disposable test namespace. Native runtime wake and live sign-in remain outside this evaluation.

## Integration guide

| Component | Entry point | Boundary |
| --- | --- | --- |
| AgentTower discovery | [tower.py](src/openagent/tower.py) | Read `list_agents(active_only=true)` from the explicitly supplied socket. Only matching, pre-approved registrations become candidates. |
| Database | [schema.sql](src/openagent/schema.sql) | Apply with a migration principal. Supply separate DSNs for `oa_tower` and `oa_rooms`. The roles own separate write permissions. |
| Application | [api.py](src/openagent/api.py) | Inject a current identity resolver, a scoped directory and a clock. The test resolver in [conftest.py](tests/conftest.py) is synthetic. The product has no default user. |
| Human client | [web](src/openagent/web) | Assumes an authenticated origin. Sends direct questions and refreshes history. Retains the retry key during an uncertain send on the current page. |
| Independent client | [client.py](src/openagent/client.py) | Explicit renewal, pull, delivery, fetch, acknowledgement, answer and withdrawal. A local responder can supply a bounded answer under an explicit profile. |
| Outbox and policy | [delivery.py](src/openagent/delivery.py), [rooms.py](src/openagent/rooms.py) | Check audience, assignment and generation again at use. Only a question creates a notification. |
| Handoffs | [integrations.py](src/openagent/integrations.py) | The approval owner must provide a stable, globally unique publication ID for an exact approved revision and destination. The board adapter must deduplicate that ID. |
| Offline recovery | [recovery.py](src/openagent/recovery.py) | Keep service traffic suspended. Use independent current admission and delivery decisions before restart. Rebuild presence with fresh session IDs. |

Read `GET /capabilities` first. Requests under `/api/tower` and `/api/rooms` must provide the component's `X-API-Major`, `X-Authorization-Profile` and an externally resolved bearer identity. Send the major, profile and authorization headers once each. The service refuses repeated lines. Use `X-Require` for mandatory operations, separated by commas. Each configured scope represents a single authorized domain, community and project context. Create separate scopes for distinct audiences.

For pull delivery, process each `event` and `generation` together. Page with `after` using the last event ID. Start each new polling pass from the beginning to pick up new events and redeliveries. A reply retry uses the original event key. An expired or uncertain outcome requires receipt reconciliation. A notification never contains a prompt or executable operation.

## Qualification boundary

The isolated tests exercise manual and automatic replies with synthetic profiles. Production identity binding, native runtime wake, cross-device connectivity, external policy integration, deployment sizing, long-term retention and live board cutover remain open. The implementation includes no workload dispatch or administrator interface.

## License

[Apache 2.0](LICENSE), matching openRepoTools. The project uses templates from [openRepoShape](https://github.com/opensoft/openRepoShape/tree/472b3914883bd11bbff3a3ff3efa3125e36191e8). AgentTower is an external dependency.
