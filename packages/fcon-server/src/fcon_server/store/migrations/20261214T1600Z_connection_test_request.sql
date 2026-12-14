-- A connection's test asked for on its page (run-actions, design decision 3).
-- Expand-only: one new table, which the previous release ignores.

-- Rows change: one test of one connection asked for by a person, to be run by
-- a worker hosting `package` at `version`, a package version that uses the
-- connection. Queued, then claimed by a worker (its token and a lease by the
-- database's clock, ADR 0029; a lease that ran out is claimed again), then
-- done; its outcome is the connection's last test (fcon.connection_test).
-- The worker's claim reads across tenants, as the engine's claim (ADR 0030).
CREATE TABLE fcon.connection_test_request (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL,
    package text COLLATE pg_c_utf8 NOT NULL,
    version text COLLATE pg_c_utf8 NOT NULL,
    state text NOT NULL CONSTRAINT connection_test_request_state CHECK (state IN ('queued', 'claimed', 'done')),
    claim_token uuid,
    lease_ends_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_test_request_claim CHECK ((state = 'claimed') = (claim_token IS NOT NULL AND lease_ends_at IS NOT NULL))
);

-- At most one open request per connection: a second press finds it (written
-- ON CONFLICT DO NOTHING). Small, as only open requests are in it, so the
-- worker's claim scans it too.
CREATE UNIQUE INDEX connection_test_request_open ON fcon.connection_test_request (tenant_id, connection)
    WHERE state <> 'done';
