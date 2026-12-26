-- Apply with a migration identity. Runtime roles cannot alter either schema.
SELECT pg_advisory_xact_lock(11403);
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'oa_tower') THEN
        CREATE ROLE oa_tower LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'oa_rooms') THEN
        CREATE ROLE oa_rooms LOGIN;
    END IF;
END $$;
CREATE SCHEMA IF NOT EXISTS tower;
CREATE SCHEMA IF NOT EXISTS rooms;
CREATE TABLE IF NOT EXISTS tower.presence (
    scope text NOT NULL, principal text NOT NULL, session_id text NOT NULL,
    device text NOT NULL, runtime text NOT NULL, registration text NOT NULL,
    until_at bigint NOT NULL, withdrawn boolean NOT NULL DEFAULT false,
    PRIMARY KEY (scope, session_id)
);
CREATE TABLE IF NOT EXISTS tower.assignment (
    scope text NOT NULL, conversation text NOT NULL, principal text NOT NULL,
    session_id text NOT NULL, generation bigint NOT NULL,
    PRIMARY KEY (scope, conversation, principal),
    FOREIGN KEY (scope, session_id) REFERENCES tower.presence
);
-- A capability check holds share locks until the Rooms transaction finishes.
CREATE OR REPLACE FUNCTION tower.current_receiver(
    s text, p text, sid text, conversation_id text, gen bigint, at_time bigint,
    device_id text, runtime_id text, registered text
) RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT coalesce((
        SELECT true FROM tower.assignment a JOIN tower.presence b USING(scope, session_id, principal)
        WHERE a.scope=s AND a.conversation=conversation_id AND a.principal=p
        AND a.session_id=sid AND a.generation=gen AND NOT b.withdrawn
        AND b.device=device_id AND b.runtime=runtime_id AND b.registration=registered
        AND b.until_at > at_time FOR SHARE OF a,b
    ), false)
$$;
REVOKE ALL ON FUNCTION tower.current_receiver FROM PUBLIC;
GRANT USAGE ON SCHEMA tower TO oa_tower, oa_rooms;
GRANT EXECUTE ON FUNCTION tower.current_receiver TO oa_rooms;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA tower TO oa_tower;

CREATE TABLE IF NOT EXISTS rooms.room (
    id text PRIMARY KEY, scope text NOT NULL, title text NOT NULL, owner_id text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('general','open','private','direct')),
    parent text REFERENCES rooms.room, closed boolean NOT NULL DEFAULT false,
    counter bigint NOT NULL DEFAULT 0, floor bigint NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS community_general ON rooms.room(scope) WHERE kind='general';
CREATE TABLE IF NOT EXISTS rooms.member (
    room_id text REFERENCES rooms.room, principal text NOT NULL,
    state text NOT NULL CHECK(state IN ('invited','joined','declined','revoked','left')),
    first_seq bigint NOT NULL, cursor bigint NOT NULL DEFAULT 0, invite_until bigint,
    PRIMARY KEY(room_id,principal)
);
CREATE TABLE IF NOT EXISTS rooms.message (
    id text PRIMARY KEY, room_id text NOT NULL REFERENCES rooms.room, seq bigint NOT NULL,
    author text NOT NULL, body text NOT NULL, recipient text, parent text REFERENCES rooms.message,
    kind text NOT NULL CHECK(kind IN ('question','answer','note','summary')),
    retry_key text NOT NULL, created bigint NOT NULL, acknowledged bigint,
    UNIQUE(room_id,seq), UNIQUE(room_id,author,retry_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_answer ON rooms.message(parent,author) WHERE kind='answer';
CREATE TABLE IF NOT EXISTS rooms.outbox (
    event text PRIMARY KEY, message_id text UNIQUE NOT NULL REFERENCES rooms.message,
    expires bigint NOT NULL, delivered bigint, generation bigint, completed boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS rooms.delivery (
    event text REFERENCES rooms.outbox, generation bigint NOT NULL, delivered bigint NOT NULL,
    PRIMARY KEY(event,generation)
);
CREATE TABLE IF NOT EXISTS rooms.reply_budget (
    scope text NOT NULL, grant_id text NOT NULL, spent integer NOT NULL,
    PRIMARY KEY(scope,grant_id)
);
CREATE TABLE IF NOT EXISTS rooms.publication (
    source_id text NOT NULL REFERENCES rooms.room, revision text NOT NULL, destination text NOT NULL,
    body text NOT NULL, receipt text NOT NULL UNIQUE, PRIMARY KEY(source_id,revision,destination)
);
GRANT USAGE ON SCHEMA rooms TO oa_rooms;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA rooms TO oa_rooms;

-- Feature 002. Retain the original room ledger and outbox.
CREATE OR REPLACE FUNCTION tower.bound_sender(
    s text, p text, sid text, at_time bigint, device_id text, runtime_id text, registered text
) RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT coalesce((
        SELECT true FROM tower.presence b
        WHERE b.scope=s AND b.principal=p AND b.session_id=sid AND NOT b.withdrawn
          AND b.device=device_id AND b.runtime=runtime_id AND b.registration=registered
          AND b.until_at>at_time FOR SHARE
    ), false)
$$;
REVOKE ALL ON FUNCTION tower.bound_sender FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tower.bound_sender TO oa_rooms;

CREATE TABLE IF NOT EXISTS rooms.initiation (
    scope text NOT NULL, author text NOT NULL, retry_key text NOT NULL,
    session_id text NOT NULL, message_id text UNIQUE NOT NULL REFERENCES rooms.message,
    confirmed bigint, PRIMARY KEY(scope,author,retry_key)
);
CREATE TABLE IF NOT EXISTS rooms.initiation_budget (
    scope text NOT NULL, grant_id text NOT NULL, spent integer NOT NULL,
    PRIMARY KEY(scope,grant_id)
);
GRANT SELECT, INSERT, UPDATE ON rooms.initiation,rooms.initiation_budget TO oa_rooms;
