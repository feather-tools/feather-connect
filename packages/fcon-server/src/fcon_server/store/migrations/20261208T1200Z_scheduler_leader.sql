-- The scheduler's leader row (scheduler, design decisions 1 and 2; ADR 0035).
-- Expand-only: one new table, with its one row.

-- Rows change: one row, the product's, so no tenant (ADR 0035). The server
-- that takes the leader lock raises term and names itself (host:pid) and
-- since when; every decision the scheduler writes first reads the row at its
-- term, so a leader whose term has passed writes nothing. Only
-- fcon_server.engine.leader writes it, with no audit record.
CREATE TABLE fcon.scheduler_leader (
    id integer NOT NULL CONSTRAINT scheduler_leader_one_row CHECK (id = 1),
    term bigint NOT NULL CONSTRAINT scheduler_leader_term CHECK (term >= 0),
    server text,
    since timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (id)
);

INSERT INTO fcon.scheduler_leader (id, term, created_at, created_by, updated_at, updated_by, row_version)
VALUES (
    1,
    0,
    current_setting('fcon.now')::timestamptz,
    'system:migration',
    current_setting('fcon.now')::timestamptz,
    'system:migration',
    1
);
