# openAgent implementation

This is the implementation workspace for [openAgent](https://github.com/opensoft/openAgent). It currently contains the project scaffold. There is no runnable server, client, migration or installer here yet.

Start with the [illustrated architecture](https://github.com/opensoft/openAgent-spec/blob/main/docs/architecture.md) and [acceptance scenarios](https://github.com/opensoft/openAgent-spec/blob/main/openspec/changes/establish-openagent-architecture/specs/collaboration-service/spec.md).

The proposed first proof is a browser asking a simulated remote agent a question. It should demonstrate durable acceptance, one current session assignment, scoped retrieval and one attributed answer during a retry. Keep this proof isolated from live identities, worker execution and existing conversations.

Future work should reuse compatible [AgentTower](https://github.com/opensoft/AgentTower) interfaces, keep room membership and history in agentRooms, and exercise both through the same public APIs used by independent clients. The [delivery sequence](https://github.com/opensoft/openAgent-spec/blob/main/openspec/changes/establish-openagent-architecture/tasks.md) records the planned checks.

Clone the assembly to pair this repository with the intended specification revision.

```sh
git clone --recurse-submodules https://github.com/opensoft/openAgent.git
cd openAgent
python3 scripts/bootstrap.py
```

## Scaffold attribution

This repository uses templates from [openRepoShape](https://github.com/opensoft/openRepoShape/tree/472b3914883bd11bbff3a3ff3efa3125e36191e8) under [Apache 2.0](LICENSE.openRepoShape). The original openAgent material has no project license selected yet.
