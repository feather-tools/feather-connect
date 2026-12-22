-- OAuth2 tokens shared across workers (oauth2-tokens, design decisions 4, 8
-- and 9; ADR 0044). Expand-only: one new table, and three columns that are
-- optional or have a default, which the previous release ignores. The rules
-- on tokens live in fcon_server.connections; the checks here only keep a bug
-- from storing what those rules refuse.

-- Rows change: the sign-in of one side of one connection, shared by every
-- worker. The access token and a rotated refresh token are sealed under
-- FCON_ENCRYPTION_KEY (ADR 0036), each with the id of the key that sealed it;
-- refresh_hash is a keyed hash of the refresh token in force, unique per
-- tenant so two sides never hold one (B3, C3). generation moves with every
-- operator edit, and a refresh's write lands only at the generation and
-- lease it read (A3, B5). recent_calls are the times of the last token calls,
-- each reserved before it is made (B7, C6). failure is the last refusal: an
-- OAuth2 code the hub recognises, or one of its own, never the system's words
-- (B8). A pause after a second rejection is tied to the token turned down (C4).
CREATE TABLE fcon.connection_token (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connection_token_connection_rule CHECK (connection ~ '^[a-z][a-z0-9-]{0,63}$'),
    side text COLLATE pg_c_utf8 NOT NULL CONSTRAINT connection_token_side CHECK (side IN ('read', 'write')),
    generation bigint NOT NULL DEFAULT 0,
    fingerprint text COLLATE pg_c_utf8,
    token_id uuid,
    access_sealed bytea,
    access_key_id text COLLATE pg_c_utf8,
    expires_at timestamptz,
    stale_token_id uuid,
    refresh_sealed bytea,
    refresh_key_id text COLLATE pg_c_utf8,
    refresh_hash text COLLATE pg_c_utf8,
    refresh_hash_key_id text COLLATE pg_c_utf8,
    lease_id uuid,
    lease_until timestamptz,
    next_attempt_at timestamptz,
    backoff_s integer CONSTRAINT connection_token_backoff CHECK (backoff_s > 0),
    recent_calls timestamptz[] NOT NULL DEFAULT '{}',
    failed_at timestamptz,
    failure text COLLATE pg_c_utf8 CONSTRAINT connection_token_failure CHECK (failure IN (
        'invalid_grant', 'invalid_client', 'invalid_scope', 'unauthorized_client', 'unsupported_grant_type',
        'invalid_request', 'refused', 'rejected', 'short_lived', 'address'
    )),
    paused_until timestamptz,
    paused_token_id uuid,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_token_unique UNIQUE (tenant_id, connection, side),
    CONSTRAINT connection_token_access CHECK (
        (token_id IS NULL) = (access_sealed IS NULL)
        AND (access_sealed IS NULL) = (access_key_id IS NULL)
        AND (access_sealed IS NULL) = (expires_at IS NULL)
    ),
    CONSTRAINT connection_token_refresh CHECK ((refresh_sealed IS NULL) = (refresh_key_id IS NULL)),
    CONSTRAINT connection_token_refresh_hash CHECK ((refresh_hash IS NULL) = (refresh_hash_key_id IS NULL)),
    CONSTRAINT connection_token_lease CHECK ((lease_id IS NULL) = (lease_until IS NULL)),
    CONSTRAINT connection_token_failed CHECK ((failed_at IS NULL) = (failure IS NULL)),
    CONSTRAINT connection_token_paused CHECK ((paused_until IS NULL) = (paused_token_id IS NULL))
);

CREATE UNIQUE INDEX connection_token_refresh_hash_unique
    ON fcon.connection_token (tenant_id, refresh_hash) WHERE refresh_hash IS NOT NULL;

-- The fingerprint of the token and base addresses a sign-in secret was saved
-- under; a secret saved under others is refused before any call (C1). Null
-- for a secret that is no sign-in's, and for those saved before this release.
ALTER TABLE fcon.connection_secret ADD COLUMN addresses_fingerprint text;

-- Whether the task has used its one free rerun after a rejected token (B6).
ALTER TABLE fcon.task ADD COLUMN sign_in_rerun_used boolean NOT NULL DEFAULT false;

-- Whether the attempt counts among the delivery's tries: the free rerun's
-- does not (C5).
ALTER TABLE fcon.delivery_attempt ADD COLUMN is_chargeable boolean NOT NULL DEFAULT true;
