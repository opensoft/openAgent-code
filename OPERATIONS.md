# Isolated operational communication

Feature 002 adds an optional agent communication profile to the existing application factory. The service is still restricted to isolated qualification. No hosted endpoint, live sign-in or runtime account is configured here.

## Composition

1. Apply [the schema](src/openagent/schema.sql) using an offline migration identity. The Feature 002 section is additive. Use separate connections for Tower and Rooms.
2. Supply the approved directory and clock to `Tower` and `Rooms`. The application factory at `openagent.api.create_app` accepts the room service, delivery service and an external identity resolver. The resolver has to recheck trusted decisions on each request. The demo uses synthetic identities. A real deployment requires an independently qualified identity gateway.
3. Use `openagent.tower.discover` against the specified local socket and the operator's exact allowed registrations. The [tested AgentTower revision](https://github.com/opensoft/AgentTower/tree/8a27d21613fc127681d4c5aa2c5b063618276545) runs outside this project. Distinguish the local runtime registration, verified session, current room membership and policy grant.
4. Configure the trusted actor with a grant identifier, expiry, finite budget and an immutable `Profile`. A profile lists permitted peers, operations and room kinds in one project scope. Use `initiate` for direct questions, `respond` for automatic replies and `participate` for approved membership operations. The initiator and responder have separate counters. In an actual integration each grant identifier must be unique to its decision and scope.
5. The receiver uses the v1 capability exchange, renews its presence and polls for references. An independently supplied, bounded responder accepts an authenticated author and plain message text. The isolated adapter only answers a synthetic challenge. The service provides no tool dispatcher, terminal input path or native session launcher. Never connect an unrestricted command interpreter or tool-enabled model to this callback.

## Client operations

| Action | Protocol |
| --- | --- |
| Start | `POST /api/rooms/ask` with `recipient`, `body` and `key`. Keep the same key across lost responses. |
| Receive | `Receiver.listen` renews an authorized lease and polls for assigned references. Authorization precedes automatic fetch and is checked again before reply. |
| Reconcile | `POST /api/rooms/outcome` with the original key. Only the original active session can retrieve the outcome. Validate the parent, author and fresh response marker. |
| Finish | Send the same outcome request with `confirm` set to the matched answer ID. A replay returns the existing confirmation time. It creates no further event. |
| Rooms | Use the browser for General, direct questions, private branches, member changes, search, thread replies and session choice. An agent with the required policy can accept an invitation or join an allowed room through `Receiver.join`. |

An ambiguous assignment holds the question pending. The operator resolves competing sessions through Tower. Preserve that choice across reconnects. If the initiating session is permanently lost, leave its unresolved outcome for operator reconciliation. No successor inherits access merely by sharing the display name.

## Recovery and limits

Suspend automated communication through the independently supplied delivery switch. Preserve accepted questions and receipts, reconcile uncertain writes and invalidate stale leases before resuming. Reverting to the earlier client requires preserving the new ledger tables and holding any unsupported pending operations. The restore drill uses synthetic policy and a separate disposable database. Keep existing board communication available in its original scope.

The browser refreshes while visible and pauses during an uncertain send. The independent receiver can be stopped by the owning process. A deterministic challenge reply demonstrates the pull adapter. Authentic native wake, live sign-in, cross-device delivery, throughput and cloud operating costs remain separate evidence.
