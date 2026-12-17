-- Events and readiness (events-and-readiness, design § Tables; ADRs 0038 and
-- 0039). Expand-only: four new tables, and new columns that are optional or
-- have a default, which the previous release ignores.

-- Rows change, the engine's own work, without an audit record (ADR 0030): one
-- row per event taken (design decision 1). Its slice is the key's hash bucket;
-- a full event's payload is the record (none when it says the record was
-- deleted), a trigger event only names its key. The envelope (event_id to
-- correlation_id) is kept apart from the record. A claim adds a token and an
-- expiry; a fetch that failed adds tries and a "not before"; a sealed event
-- names its version. One day per partition, made ahead by the upgrade, so the
-- inbox expires a day at a time (ADR 0039). No default partition.
CREATE TABLE fcon.inbox_event (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    dataset_id uuid NOT NULL,
    partition_id uuid NOT NULL,
    kind text NOT NULL CONSTRAINT inbox_event_kind CHECK (kind IN ('full', 'trigger')),
    key text COLLATE pg_c_utf8 NOT NULL,
    sequence bigint,
    payload jsonb,
    is_deleted boolean NOT NULL DEFAULT false,
    event_id text COLLATE pg_c_utf8 NOT NULL,
    source text,
    type text,
    event_time timestamptz,
    subject text,
    correlation_id text,
    state text NOT NULL CONSTRAINT inbox_event_state CHECK (state IN ('waiting', 'done', 'set_aside')),
    event_claim_token uuid,
    claim_expires_at timestamptz,
    tries integer NOT NULL DEFAULT 0 CONSTRAINT inbox_event_tries CHECK (tries >= 0),
    not_before timestamptz,
    version_id uuid,
    -- Done without being sealed: older than the newest event kept for its key (the owner's choice A).
    is_older_than_kept boolean NOT NULL DEFAULT false,
    PRIMARY KEY (tenant_id, id, created_at),
    CONSTRAINT inbox_event_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT inbox_event_of_partition FOREIGN KEY (tenant_id, partition_id) REFERENCES fcon.partition (tenant_id, id),
    CONSTRAINT inbox_event_of_version FOREIGN KEY (tenant_id, version_id) REFERENCES fcon.version (tenant_id, id),
    CONSTRAINT inbox_event_full_or_trigger CHECK (kind = 'full' OR (payload IS NULL AND NOT is_deleted))
) PARTITION BY RANGE (created_at);

-- The claim: a slice's waiting events, by key, the source's order, then the order stored.
CREATE INDEX inbox_event_waiting ON fcon.inbox_event (tenant_id, partition_id, key, sequence, created_at, id)
    WHERE state = 'waiting';
CREATE INDEX inbox_event_partition ON fcon.inbox_event (tenant_id, partition_id);
-- Readiness's quiet time: the dataset's latest event.
CREATE INDEX inbox_event_dataset ON fcon.inbox_event (tenant_id, dataset_id, created_at);
CREATE INDEX inbox_event_version ON fcon.inbox_event (tenant_id, version_id);

-- Rows change, the engine's own work: each event id taken, once per dataset
-- (design decision 1; point 8). Inserted before its event with ON CONFLICT DO
-- NOTHING; an id already there counts a repeat. Expires with the dataset's
-- keep-events.
CREATE TABLE fcon.inbox_event_id (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    dataset_id uuid NOT NULL,
    event_id text COLLATE pg_c_utf8 NOT NULL,
    repeats integer NOT NULL DEFAULT 0 CONSTRAINT inbox_event_id_repeats CHECK (repeats >= 0),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, dataset_id, event_id),
    CONSTRAINT inbox_event_id_of_dataset FOREIGN KEY (tenant_id, dataset_id)
        REFERENCES fcon.catalog_entry (tenant_id, id)
);

-- Retention deletes a dataset's taken ids older than its keep-events.
CREATE INDEX inbox_event_id_created_at ON fcon.inbox_event_id (tenant_id, dataset_id, created_at);

-- Rows change, the engine's own work: one per dataset and record key, the
-- number and own time of the newest full event sealed for that key (design
-- decision 4, "A record's newest event kept"; the owner's choice A,
-- 17-Dec-2026). An event older than it is never sealed. It lives while the
-- dataset does, like record state.
CREATE TABLE fcon.inbox_key (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    dataset_id uuid NOT NULL,
    key text COLLATE pg_c_utf8 NOT NULL,
    newest_sequence bigint,
    newest_event_time timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, dataset_id, key),
    CONSTRAINT inbox_key_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id)
);

-- Rows change: one per flow, period start and split value ('' when the flow
-- has no split), made the first time it is checked (design decision 5). The
-- engine's checks write it without an audit record; an operator's close is
-- audited. waiting_for is a short JSON list the commands show.
CREATE TABLE fcon.readiness_period (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    flow_id uuid NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    split_value text COLLATE pg_c_utf8 NOT NULL DEFAULT '',
    state text NOT NULL CONSTRAINT readiness_period_state
        CHECK (state IN ('waiting', 'ready', 'fired', 'late', 'warned', 'ignored')),
    is_closed boolean NOT NULL DEFAULT false,
    waiting_for jsonb NOT NULL DEFAULT '[]',
    firing integer NOT NULL DEFAULT 1 CONSTRAINT readiness_period_firing CHECK (firing IN (1, 2)),
    tries integer NOT NULL DEFAULT 0 CONSTRAINT readiness_period_tries CHECK (tries >= 0),
    run_id uuid,
    fired_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT readiness_period_unique UNIQUE (tenant_id, flow_id, starts_at, split_value),
    CONSTRAINT readiness_period_of_flow FOREIGN KEY (tenant_id, flow_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT readiness_period_of_run FOREIGN KEY (tenant_id, run_id) REFERENCES fcon.run (tenant_id, id),
    CONSTRAINT readiness_period_ends_after_start CHECK (ends_at > starts_at)
);

CREATE INDEX readiness_period_run ON fcon.readiness_period (tenant_id, run_id);

-- A seal task of a pushed slice runs in a host (design decision 3); every
-- existing task is not.
ALTER TABLE fcon.task ADD COLUMN is_hosted boolean NOT NULL DEFAULT false;

-- When the last sealed read of the dataset, and of each slice, started, stored
-- or not (design decision 6).
ALTER TABLE fcon.dataset_progress ADD COLUMN last_read_at timestamptz;
ALTER TABLE fcon.partition ADD COLUMN last_read_at timestamptz;
