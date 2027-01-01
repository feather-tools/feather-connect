-- The starting schema: every table of the schema fcon, as one file (issue #266; ADR 0068). It replaced the
-- 42 migrations written before the first release; `scripts/compare_schemas.py` proves that it makes the same
-- database, apart from what that script names. Like any migration it is never edited: a change adds a file
-- beside it (convention 15).
--
-- Times come from the runner's clock (fcon.now): SQL never calls now(). The checks on names, roles and
-- values only keep a bug from storing what the product's own rules refuse. Each table says whether its rows
-- change or are only added. A table comes after the ones it refers to.

CREATE SCHEMA fcon;

-- Rows only added: the runner records each upgrade it applied.
CREATE TABLE fcon.migration (
    name text COLLATE pg_c_utf8 PRIMARY KEY,
    checksum text NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL
);

-- Rows change: kind and made_from let sandboxes come in M2 (design point 1).
CREATE TABLE fcon.tenant (
    tenant_id text COLLATE pg_c_utf8 PRIMARY KEY
        CONSTRAINT tenant_id_rule CHECK (tenant_id ~ '^[a-z][a-z0-9-]{0,39}$'),
    kind text NOT NULL CONSTRAINT tenant_kind CHECK (kind IN ('production', 'sandbox')),
    made_from text COLLATE pg_c_utf8 REFERENCES fcon.tenant (tenant_id),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL
);

INSERT INTO fcon.tenant (tenant_id, kind, created_at, created_by, updated_at, updated_by, row_version)
VALUES (
    'default',
    'production',
    current_setting('fcon.now')::timestamptz,
    'system:migration',
    current_setting('fcon.now')::timestamptz,
    'system:migration',
    1
);

-- Rows only added, one month per partition (design point 16); fcon db
-- upgrade makes the months ahead. No default partition (decision 4).
CREATE TABLE fcon.audit (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    request_id text COLLATE pg_c_utf8 NOT NULL,
    table_name text COLLATE pg_c_utf8 NOT NULL,
    action text NOT NULL CONSTRAINT audit_action CHECK (action IN ('insert', 'update', 'delete', 'refused')),
    row_key text COLLATE pg_c_utf8 NOT NULL,
    before jsonb,
    after jsonb,
    reason text,
    PRIMARY KEY (tenant_id, id, created_at)
) PARTITION BY RANGE (created_at);

CREATE INDEX audit_row ON fcon.audit (tenant_id, table_name, row_key);

-- The audit log, newest first: one person's or token's, and everyone's but the system's own.
CREATE INDEX audit_created_by ON fcon.audit (tenant_id, created_by, id);
CREATE INDEX audit_people ON fcon.audit (tenant_id, id) WHERE created_by NOT LIKE 'system:%';

-- The log is never changed, whoever asks (design point 16).
CREATE FUNCTION fcon.audit_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'fcon.audit records are never changed or deleted'
        USING ERRCODE = 'insufficient_privilege';
END;
$$;

CREATE TRIGGER audit_refuse_change BEFORE UPDATE OR DELETE ON fcon.audit
    FOR EACH ROW EXECUTE FUNCTION fcon.audit_refuse_change();

-- The audit log refuses TRUNCATE too, the owner included (design point 16):
-- the rights keep the app user from it, but an app that signs in as the owner
-- would otherwise empty the log. An old month still leaves by DETACH or DROP.
CREATE TRIGGER audit_refuse_truncate BEFORE TRUNCATE ON fcon.audit
    FOR EACH STATEMENT EXECUTE FUNCTION fcon.audit_refuse_change();

-- Users, their sessions and the sign-in attempts (sign-in, design § How it is built). The rules on
-- names and passwords live in fcon_server.users.

-- Rows change: a user is never deleted, only disabled (point 2).
CREATE TABLE fcon.user (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT user_name_rule CHECK (name ~ '^[a-z0-9._@+-]{1,64}$'),
    display_name text,
    role text NOT NULL
        CONSTRAINT user_role CHECK (role IN ('viewer', 'operator', 'administrator')),
    state text NOT NULL CONSTRAINT user_state CHECK (state IN ('active', 'disabled')),
    is_hold_approver boolean NOT NULL DEFAULT false,
    is_personal_data_reader boolean NOT NULL DEFAULT false,
    password_hash text NOT NULL,
    must_choose_password boolean NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT user_name_unique UNIQUE (tenant_id, name)
);

-- Rows change: signing out sets ended_at; nothing is deleted (point 4). The
-- browser holds the id; only its SHA-256 is kept here.
CREATE TABLE fcon.session (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    id_hash text COLLATE pg_c_utf8 NOT NULL,
    form_token text COLLATE pg_c_utf8 NOT NULL,
    made_by text NOT NULL CONSTRAINT session_made_by CHECK (made_by IN ('password')),
    address text,
    user_agent text,
    last_seen_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    ended_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT session_of_user FOREIGN KEY (tenant_id, user_id) REFERENCES fcon.user (tenant_id, id),
    CONSTRAINT session_id_hash_unique UNIQUE (tenant_id, id_hash)
);

CREATE INDEX session_user_id ON fcon.session (tenant_id, user_id);

-- Rows only added; sign-in removes those older than a day (decision 3). The
-- name is what was typed, lowercased: it need not be a user's.
CREATE TABLE fcon.sign_in_attempt (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL,
    address text COLLATE pg_c_utf8 NOT NULL,
    outcome text NOT NULL CONSTRAINT sign_in_attempt_outcome CHECK (outcome IN ('succeeded', 'refused', 'waited')),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id)
);

CREATE INDEX sign_in_attempt_name ON fcon.sign_in_attempt (tenant_id, name, created_at);
CREATE INDEX sign_in_attempt_address ON fcon.sign_in_attempt (tenant_id, address, created_at);

-- The catalog and the operator's settings (catalog-and-settings, design § How it is built). The rules
-- on names and values live in fcon_server.catalog.

-- Rows only added: one recorded version of one package, never changed
-- (decision 2). checksum is the SHA-256 of its definitions, spelled canonically.
CREATE TABLE fcon.package_version (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT package_version_package_rule CHECK (package ~ '^[a-z][a-z0-9-]{0,63}$'),
    version text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT package_version_version_rule CHECK (char_length(version) BETWEEN 1 AND 64),
    checksum text COLLATE pg_c_utf8 NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT package_version_unique UNIQUE (tenant_id, package, version)
);

-- Rows change: the stable identity of one flow, dataset or route (decision 1).
-- A rename changes name in place; package_version_id is the latest recorded
-- version of its package that declares it; is_in_code says whether the latest
-- recorded version of its package still does (decision 7).
CREATE TABLE fcon.catalog_entry (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    kind text NOT NULL CONSTRAINT catalog_entry_kind CHECK (kind IN ('flow', 'dataset', 'route')),
    name text COLLATE pg_c_utf8 NOT NULL,
    package text COLLATE pg_c_utf8 NOT NULL,
    package_version_id uuid NOT NULL,
    is_in_code boolean NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT catalog_entry_name_unique UNIQUE (tenant_id, name),
    CONSTRAINT catalog_entry_of_package_version FOREIGN KEY (tenant_id, package_version_id)
        REFERENCES fcon.package_version (tenant_id, id)
);

CREATE INDEX catalog_entry_package_version_id ON fcon.catalog_entry (tenant_id, package_version_id);
CREATE INDEX catalog_entry_package ON fcon.catalog_entry (tenant_id, package);

-- Rows only added: one package version's own copy of one entry's definition
-- (decision 2), as that version spelled its name, the code's whole item.
CREATE TABLE fcon.catalog_definition (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package_version_id uuid NOT NULL,
    entry_id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL,
    renamed_from text COLLATE pg_c_utf8,
    definition jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT catalog_definition_unique UNIQUE (tenant_id, package_version_id, entry_id),
    CONSTRAINT catalog_definition_of_package_version FOREIGN KEY (tenant_id, package_version_id)
        REFERENCES fcon.package_version (tenant_id, id),
    CONSTRAINT catalog_definition_of_entry FOREIGN KEY (tenant_id, entry_id)
        REFERENCES fcon.catalog_entry (tenant_id, id)
);

CREATE INDEX catalog_definition_entry_id ON fcon.catalog_definition (tenant_id, entry_id);

-- Rows change: an operator's value for one setting of one entry, in the
-- setting's canonical spelling; null once cleared, never deleted (decision 6).
CREATE TABLE fcon.operator_setting (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    entry_id uuid NOT NULL,
    setting text COLLATE pg_c_utf8 NOT NULL,
    value text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT operator_setting_unique UNIQUE (tenant_id, entry_id, setting),
    CONSTRAINT operator_setting_of_entry FOREIGN KEY (tenant_id, entry_id)
        REFERENCES fcon.catalog_entry (tenant_id, id)
);

-- The stored data (stored-versions, design § Tables): partitions, versions, their record blocks, record
-- state, each dataset's progress and the current-state snapshot. dataset_id and package_version_id are
-- plain ids, with no foreign key. The column "values" is quoted: VALUES is an SQL keyword.

-- Rows change: a dataset's slice, by its values spelled once canonically
-- (JSON, keys sorted, no spaces; design decision 10).
CREATE TABLE fcon.partition (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    "values" jsonb NOT NULL,
    values_key text COLLATE pg_c_utf8 NOT NULL,
    starts_at timestamptz,
    ends_at timestamptz,
    labels jsonb NOT NULL DEFAULT '{}',
    last_version_number bigint NOT NULL DEFAULT 0,
    position jsonb,
    last_read_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT partition_values_unique UNIQUE (tenant_id, dataset_id, values_key)
);

-- Rows change: one read of a slice, open while it reads (its read lock,
-- decision 5), then sealed with its number and commit number, or cleaned up.
CREATE TABLE fcon.version (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    partition_id uuid NOT NULL,
    read_id uuid NOT NULL,
    number bigint,
    commit_number bigint,
    kind text NOT NULL CONSTRAINT version_kind CHECK (kind IN ('complete', 'changes_only', 'starting')),
    state text NOT NULL
        CONSTRAINT version_state CHECK (state IN ('open', 'sealed', 'cleaned_up', 'lost', 'expired')),
    records_read bigint NOT NULL DEFAULT 0,
    added bigint NOT NULL DEFAULT 0,
    changed bigint NOT NULL DEFAULT 0,
    deleted bigint NOT NULL DEFAULT 0,
    unchanged bigint NOT NULL DEFAULT 0,
    package_version_id uuid,
    shape jsonb,
    read_cursor jsonb,
    position jsonb,
    lease_expires_at timestamptz,
    read_started_at timestamptz NOT NULL,
    sealed_at timestamptz,
    moved_from_partition_ids uuid[] NOT NULL DEFAULT '{}',
    block_count integer NOT NULL DEFAULT 0,
    -- Records a read refused (slice-table, design decision 2): for a dataset read from a table of slices, a
    -- record whose key another store holds is neither kept nor counted as read. The count lets a complete
    -- read that kept nothing say that other stores hold every key it read, rather than that it read nothing.
    records_refused integer NOT NULL DEFAULT 0,
    -- The latest time a read's blocks said the source closed through, kept on
    -- each of its open versions until they seal. Null when none said one.
    closed_through timestamptz,
    -- The way a version reads its slice: a batch read, a comparison, or a fetch by key (ADR 0054). Once its
    -- list has ended, a complete read keeps the list's asked ticket, for the checks of what the list lacked.
    way text NOT NULL DEFAULT 'read'
        CONSTRAINT version_way CHECK (way IN ('read', 'comparison', 'fetch')),
    list_asked bigint,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT version_of_partition FOREIGN KEY (tenant_id, partition_id) REFERENCES fcon.partition (tenant_id, id),
    CONSTRAINT version_sealed_numbered CHECK (
        state IN ('open', 'cleaned_up') OR (number IS NOT NULL AND commit_number IS NOT NULL)
    ),
    -- Also the index on the partition: an open version's number is null, and nulls never clash.
    CONSTRAINT version_number_unique UNIQUE (tenant_id, partition_id, number)
);

CREATE INDEX version_commit ON fcon.version (tenant_id, dataset_id, commit_number);
CREATE INDEX version_read ON fcon.version (tenant_id, read_id);

-- The versions a period's record counts are of.
CREATE INDEX version_sealed_at ON fcon.version (tenant_id, sealed_at) WHERE sealed_at IS NOT NULL;

-- One open read per slice and way: a second is refused at once (decision 5; ADR 0054).
CREATE UNIQUE INDEX version_one_open_per_way ON fcon.version (tenant_id, partition_id, way) WHERE state = 'open';

-- Tickets: numbers that only go up, for every machine, whatever any clock does. A read draws one
-- before each question to its source (asked), and one in the transaction that stores each block
-- (answered). ADR 0053. The upgrade grants the app user the sequence.
CREATE SEQUENCE fcon.read_ticket AS bigint;

-- Rows only added, written in bulk (ADR 0022): a version's records as one
-- zstd Parquet file each, one day per partition (decision 4, ADR 0023); the
-- upgrade makes the days ahead. No default partition.
CREATE TABLE fcon.record_block (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    version_id uuid NOT NULL,
    number integer NOT NULL,
    kind text NOT NULL CONSTRAINT record_block_kind CHECK (kind IN ('records', 'keys')),
    row_count integer NOT NULL,
    left_out_rows integer[] NOT NULL DEFAULT '{}',
    data bytea NOT NULL,
    -- The rows of a records block that were new to the dataset, which sealing lists beside its left-out rows,
    -- so a version's records can be shown as added, changed or deleted without reading older versions
    -- (decision 12).
    added_rows integer[] NOT NULL DEFAULT '{}',
    -- Each block keeps the tickets of its question and its answer (ADR 0053); each record those of the block
    -- that last settled it.
    asked bigint,
    answered bigint,
    PRIMARY KEY (tenant_id, id, created_at),
    CONSTRAINT record_block_of_version FOREIGN KEY (tenant_id, version_id) REFERENCES fcon.version (tenant_id, id)
) PARTITION BY RANGE (created_at);

CREATE INDEX record_block_version ON fcon.record_block (tenant_id, version_id, kind, number);

-- Rows change, written in bulk (ADR 0022): each record's fingerprint, slice
-- and last change. Half of each page is kept free so a seal's update is HOT
-- (decision 2). changed_version_id has no index and no foreign key, an
-- exception to convention 14: it changes on every update, and an index on
-- it would make no update HOT. Nothing looks records up by it.
CREATE TABLE fcon.record_state (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    key text COLLATE pg_c_utf8 NOT NULL,
    partition_id uuid NOT NULL,
    fingerprint bytea NOT NULL CONSTRAINT record_state_fingerprint CHECK (octet_length(fingerprint) = 32),
    changed_version_id uuid NOT NULL,
    is_present boolean NOT NULL,
    asked bigint,
    answered bigint,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT record_state_key_unique UNIQUE (tenant_id, dataset_id, key),
    CONSTRAINT record_state_of_partition FOREIGN KEY (tenant_id, partition_id) REFERENCES fcon.partition (tenant_id, id)
) WITH (fillfactor = 50);

CREATE INDEX record_state_partition ON fcon.record_state (tenant_id, partition_id);

-- Rows change: a dataset's last commit number and its position, moved only
-- inside a seal.
CREATE TABLE fcon.dataset_progress (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    dataset_id uuid NOT NULL,
    last_commit_number bigint NOT NULL DEFAULT 0,
    position jsonb,
    -- When the last sealed read of the dataset started, stored or not (events-and-readiness, design decision 6).
    last_read_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, dataset_id)
);

-- Rows change: a slice's snapshot base as of a commit number (decision 9);

-- one current base per slice.
CREATE TABLE fcon.snapshot_base (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    partition_id uuid NOT NULL,
    commit_number bigint NOT NULL,
    state text NOT NULL CONSTRAINT snapshot_base_state CHECK (state IN ('building', 'current', 'replaced', 'expired')),
    block_count integer NOT NULL DEFAULT 0,
    -- A replaced base names the base that replaced it and at which commit. A base no pin needs any more
    -- becomes 'expired', its blocks removed and its row kept, so reading as of a commit it served fails
    -- naming it.
    replaced_by_base_id uuid,
    replaced_at_commit bigint,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT snapshot_base_of_partition FOREIGN KEY (tenant_id, partition_id)
        REFERENCES fcon.partition (tenant_id, id),
    CONSTRAINT snapshot_base_replaced_by FOREIGN KEY (tenant_id, replaced_by_base_id)
        REFERENCES fcon.snapshot_base (tenant_id, id)
);

CREATE UNIQUE INDEX snapshot_base_one_current ON fcon.snapshot_base (tenant_id, partition_id) WHERE state = 'current';
CREATE INDEX snapshot_base_partition ON fcon.snapshot_base (tenant_id, partition_id, commit_number);
CREATE INDEX snapshot_base_replaced_by ON fcon.snapshot_base (tenant_id, replaced_by_base_id);

-- Rows only added, written in bulk (ADR 0022): a base's content, kept while
-- the dataset exists, so not split by day.
CREATE TABLE fcon.snapshot_block (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    base_id uuid NOT NULL,
    number integer NOT NULL,
    row_count integer NOT NULL,
    data bytea NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT snapshot_block_of_base FOREIGN KEY (tenant_id, base_id) REFERENCES fcon.snapshot_base (tenant_id, id)
);

CREATE INDEX snapshot_block_base ON fcon.snapshot_block (tenant_id, base_id, number);

-- Rows only added: a commit number someone needs kept, and why.
CREATE TABLE fcon.snapshot_pin (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    commit_number bigint NOT NULL,
    reason text NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id)
);

CREATE INDEX snapshot_pin_commit ON fcon.snapshot_pin (tenant_id, dataset_id, commit_number);

-- The engine's tables (engine-core, design decision 4; ADRs 0025 to 0027). Only fcon_server.engine writes
-- them. Leases and "not before" are the database's clock (ADR 0029).

-- Rows change: a run goes queued -> running -> succeeded, failed or
-- cancelled, or queued -> skipped with its reason (#42 round 3). Each way of
-- starting has its own key columns.
CREATE TABLE fcon.run (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    flow_id uuid NOT NULL,
    started_by text NOT NULL
        CONSTRAINT run_started_by CHECK (started_by IN ('schedule', 'hand', 'readiness', 'backfill', 'day')),
    state text NOT NULL
        CONSTRAINT run_state CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'skipped')),
    skip_reason text,
    scheduled_at timestamptz,
    start_key text COLLATE pg_c_utf8,
    day date,
    time_zone text,
    -- The slice a run is of, by its values, such as {"store": "store-01"}, when the scheduler starts it for
    -- one row of a flow's table of slices (slice-table, design decision 3). A run with none (by hand, or a
    -- flow without a table) plans every slice.
    slice jsonb,
    -- A dataset's full comparison is a run of its own, started from the dataset's own schedule beside the
    -- poll's runs (several-triggers, design decisions 2 and 3; ADR 0061 point 3).
    is_comparison boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT run_skip_reason CHECK ((state = 'skipped') = (skip_reason IS NOT NULL)),
    -- A scheduled run is keyed by its time, a day's run by its day and time
    -- zone, a readiness firing or a run by hand by a key of its own.
    CONSTRAINT run_start CHECK (
        CASE started_by
            WHEN 'schedule' THEN scheduled_at IS NOT NULL AND start_key IS NULL AND day IS NULL AND time_zone IS NULL
            WHEN 'day' THEN day IS NOT NULL AND time_zone IS NOT NULL AND scheduled_at IS NULL AND start_key IS NULL
            WHEN 'backfill' THEN scheduled_at IS NULL AND start_key IS NULL AND day IS NULL AND time_zone IS NULL
            ELSE start_key IS NOT NULL AND scheduled_at IS NULL AND day IS NULL AND time_zone IS NULL
        END
    ),
    CONSTRAINT run_of_flow FOREIGN KEY (tenant_id, flow_id) REFERENCES fcon.catalog_entry (tenant_id, id)
);

-- The run keys (#42 round 3): a start makes one run, whatever its state. Two slices scheduled at one
-- minute each get a run, and so does a comparison due at a poll's minute.
CREATE UNIQUE INDEX run_day ON fcon.run (tenant_id, flow_id, day) WHERE started_by = 'day';
CREATE UNIQUE INDEX run_start_key ON fcon.run (tenant_id, flow_id, started_by, start_key)
    WHERE started_by IN ('readiness', 'hand');

-- Running day's runs, for the day's runs to close.
CREATE INDEX run_day_running ON fcon.run (tenant_id, day) WHERE started_by = 'day' AND state = 'running';

-- The runs, newest first, paged by key.
CREATE INDEX run_created_at ON fcon.run (tenant_id, created_at, id);

-- A flow's newest run: the Flows page reads one per flow. Also the index on the flow.
CREATE INDEX run_flow_created_at ON fcon.run (tenant_id, flow_id, created_at, id);
CREATE UNIQUE INDEX run_scheduled_slice_way
    ON fcon.run (tenant_id, flow_id, (coalesce(slice, '{}'::jsonb)), is_comparison, scheduled_at)
    WHERE started_by = 'schedule';

-- Rows change: one per `fcon worker` started, in the tenant it starts in (engine-workers, design
-- decisions 4, 6 and 7; ADR 0031). Its heartbeat moves only last_heard_at and hosts, by the database's
-- clock (ADR 0029), without an audit record or a new row version, as a lease's renewal does; a clean stop
-- sets stopped_at the same way. hosts is a JSON list of {"package", "version"}: the package versions the
-- worker hosts.
CREATE TABLE fcon.worker (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    code_version text NOT NULL,
    hosts jsonb NOT NULL,
    started_at timestamptz NOT NULL,
    last_heard_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    stopped_at timestamptz,
    -- How the worker runs its package hosts (host-isolation, design decision 7), written once, when its row is
    -- added at its start: isolated (each host a user of the image's pool), unisolated (a pool, but
    -- FCON_HOSTS_UNISOLATED on) or development (no pool).
    isolation text NOT NULL
        CONSTRAINT worker_isolation CHECK (isolation IN ('isolated', 'unisolated', 'development')),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id)
);

-- The list of workers and its "gone": workers not stopped, by when last heard.
CREATE INDEX worker_last_heard_at ON fcon.worker (tenant_id, last_heard_at) WHERE stopped_at IS NULL;

-- API tokens (server-commands, design decision 1; ADR 0032). The rules on names, roles and expiry live in
-- fcon_server.users.tokens.

-- Rows change: revoking sets revoked_at; a token is never deleted. The caller
-- holds the token; only its SHA-256 is kept here, looked up on every request.
-- No token carries the administrator's role.
CREATE TABLE fcon.api_token (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT api_token_name_rule CHECK (name ~ '^[a-z0-9][a-z0-9._-]{0,63}$'),
    role text NOT NULL CONSTRAINT api_token_role CHECK (role IN ('viewer', 'operator')),
    is_personal_data_allowed boolean NOT NULL,
    token_hash text COLLATE pg_c_utf8 NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    -- A token belongs to a user and never acts above it (the owner's answer A on #57).
    user_id uuid NOT NULL,
    -- The approver grant on a token (decision 9): it decides holds only when its user has the grant too.
    is_hold_approver boolean NOT NULL DEFAULT false,
    -- A token may do all its role allows, or only publish (package-registry, design decision 7).
    scope text NOT NULL DEFAULT 'all' CONSTRAINT api_token_scope CHECK (scope IN ('all', 'publish')),
    -- When the token was last used, written at most once an hour; null for one never used.
    last_used_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT api_token_name_unique UNIQUE (tenant_id, name),
    CONSTRAINT api_token_hash_unique UNIQUE (tenant_id, token_hash),
    CONSTRAINT api_token_of_user FOREIGN KEY (tenant_id, user_id) REFERENCES fcon.user (tenant_id, id)
);

CREATE INDEX api_token_user ON fcon.api_token (tenant_id, user_id);

-- The delivery ledger (delivery-ledger, design § Tables; ADRs 0033 and 0034). The rules on moves, order
-- and holds live in fcon_server.delivery.

-- Rows only added: a route's starting point, the dataset's last commit when
-- the route was added or switched on again (decision 6).
CREATE TABLE fcon.route_start (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    route_id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    as_of_commit bigint NOT NULL,
    reason text NOT NULL CONSTRAINT route_start_reason CHECK (reason IN ('added', 'restarted')),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT route_start_of_route FOREIGN KEY (tenant_id, route_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT route_start_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id)
);

CREATE INDEX route_start_route ON fcon.route_start (tenant_id, route_id);
CREATE INDEX route_start_dataset ON fcon.route_start (tenant_id, dataset_id);

-- Rows change: one delivery of a route, slice and commit, sending its
-- version's changes or the slice's state as of its commit (decision 1), in
-- the states of issue 31 round 3 (decision 5). The counts are added to as
-- each block is done (decision 4). The hold that holds a delivery names it.
-- What a delivery waits behind is computed when shown, never stored.
CREATE TABLE fcon.delivery (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    route_id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    partition_id uuid NOT NULL,
    version_id uuid,
    commit_number bigint NOT NULL,
    kind text NOT NULL
        CONSTRAINT delivery_kind CHECK (kind IN ('live', 'starting', 'catch_up', 'moved_out', 'replay', 'released', 'forced')),
    content text NOT NULL CONSTRAINT delivery_content CHECK (content IN ('changes', 'state', 'records', 'kept')),
    state text NOT NULL CONSTRAINT delivery_state CHECK (
        state IN (
            'waiting', 'applying', 'applied', 'failed', 'held', 'skipped', 'superseded', 'reversing', 'reversed',
            'lost'
        )
    ),
    reason text,
    replay_of_id uuid,
    package_version_id uuid,
    block_size integer CONSTRAINT delivery_block_size CHECK (block_size > 0),
    applied bigint NOT NULL DEFAULT 0,
    already_current bigint NOT NULL DEFAULT 0,
    refused bigint NOT NULL DEFAULT 0,
    set_aside bigint NOT NULL DEFAULT 0,
    waiting_for_approval bigint NOT NULL DEFAULT 0,
    waiting_for_parent bigint NOT NULL DEFAULT 0,
    replaced bigint NOT NULL DEFAULT 0,
    -- The delivery that superseded it; the attempt its tries count from, set by every move to waiting or
    -- reversing; a state delivery's block count, kept at its first attempt; its own snapshot pin, which is let
    -- go when it reaches a final state (the pin's row is then removed); and when it was last applied, which
    -- says which delivery of a slice may be reversed (design decisions 5 and 7).
    superseded_by_id uuid,
    applied_at timestamptz,
    tries_from_attempt integer NOT NULL DEFAULT 1,
    block_count integer,
    pin_id uuid,
    -- What judging the whole delivery decided, before its first write, with the fingerprint of the
    -- policy it was judged under, so a resumed attempt judges it again only when that changed; and how
    -- many of its changes each rule matched, by the rule's name, held or only watched. Audited with the
    -- row, so never a record's key or value.
    -- A released delivery of kept changes has the content `kept`: it sends them as they were kept.
    -- `waiting_for_earlier` counts the records taken out of it to wait behind an earlier change.
    waiting_for_earlier bigint NOT NULL DEFAULT 0,
    verdict jsonb,
    verdict_policy text,
    matched_by_rule jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT delivery_of_route FOREIGN KEY (tenant_id, route_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT delivery_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT delivery_of_partition FOREIGN KEY (tenant_id, partition_id) REFERENCES fcon.partition (tenant_id, id),
    CONSTRAINT delivery_of_version FOREIGN KEY (tenant_id, version_id) REFERENCES fcon.version (tenant_id, id),
    CONSTRAINT delivery_replay_of FOREIGN KEY (tenant_id, replay_of_id) REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT delivery_of_package_version FOREIGN KEY (tenant_id, package_version_id)
        REFERENCES fcon.package_version (tenant_id, id),
    CONSTRAINT delivery_changes_of_version CHECK (content <> 'changes' OR version_id IS NOT NULL),
    CONSTRAINT delivery_superseded_by FOREIGN KEY (tenant_id, superseded_by_id)
        REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT delivery_pin FOREIGN KEY (tenant_id, pin_id)
        REFERENCES fcon.snapshot_pin (tenant_id, id) ON DELETE SET NULL (pin_id),
    CONSTRAINT delivery_verdict_policy CHECK ((verdict IS NULL) = (verdict_policy IS NULL))
);

-- One live delivery per route and version: a seal's ON CONFLICT DO NOTHING.
CREATE UNIQUE INDEX delivery_live ON fcon.delivery (tenant_id, route_id, version_id) WHERE kind = 'live';

-- Order: per route and slice, by commit number, ties by id (decision 3). Also the route's index.
CREATE INDEX delivery_order ON fcon.delivery (tenant_id, route_id, partition_id, commit_number);
CREATE INDEX delivery_dataset ON fcon.delivery (tenant_id, dataset_id);
CREATE INDEX delivery_partition ON fcon.delivery (tenant_id, partition_id);
CREATE INDEX delivery_version ON fcon.delivery (tenant_id, version_id);
CREATE INDEX delivery_replay_of_id ON fcon.delivery (tenant_id, replay_of_id);
CREATE INDEX delivery_package_version ON fcon.delivery (tenant_id, package_version_id);
CREATE INDEX delivery_superseded_by_id ON fcon.delivery (tenant_id, superseded_by_id);
CREATE INDEX delivery_pin_id ON fcon.delivery (tenant_id, pin_id);

-- A backstop: one starting, catch-up or moved-out delivery of a route and slice per commit, over the
-- deliveries still to finish only: a route restarted twice at one commit, its first start skipped, gets
-- a second.
CREATE UNIQUE INDEX delivery_one_state_per_commit ON fcon.delivery (tenant_id, route_id, partition_id, commit_number, kind)
    WHERE kind IN ('starting', 'catch_up', 'moved_out') AND state IN ('waiting', 'held', 'applying', 'failed', 'reversing');

-- A route's deliveries, newest first, and its failed, held and waiting ones; a period's deliveries.
CREATE INDEX delivery_route_created_at ON fcon.delivery (tenant_id, route_id, created_at, id);
CREATE INDEX delivery_open ON fcon.delivery (tenant_id, route_id, state)
    WHERE state IN ('waiting', 'applying', 'held', 'failed', 'reversing');
CREATE INDEX delivery_created_at ON fcon.delivery (tenant_id, created_at);

-- Rows change: one table for the four kinds of task (decision 4). A task
-- goes queued -> claimed -> done, and back, waits or ends as #42 round 3's
-- table says; the claim token fences every write of the claim that holds it.
CREATE TABLE fcon.task (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    kind text NOT NULL CONSTRAINT task_kind CHECK (kind IN ('plan', 'read', 'seal', 'deliver')),
    state text NOT NULL
        CONSTRAINT task_state CHECK (state IN ('queued', 'claimed', 'waiting', 'done', 'failed', 'cancelled')),
    run_id uuid,
    flow_id uuid NOT NULL,
    package_version text NOT NULL,
    partition_id uuid,
    delivery_id uuid,
    priority text NOT NULL CONSTRAINT task_priority CHECK (priority IN ('high', 'normal', 'low')),
    not_before timestamptz NOT NULL DEFAULT statement_timestamp(),
    tries_spent integer NOT NULL DEFAULT 0 CONSTRAINT task_tries_spent CHECK (tries_spent >= 0),
    claim_count integer NOT NULL DEFAULT 0 CONSTRAINT task_claim_count CHECK (claim_count >= 0),
    claim_token uuid,
    lease_ends_at timestamptz,
    waiting_reason text
        CONSTRAINT task_waiting_reason CHECK (waiting_reason IN ('predecessor', 'hours', 'budget', 'parent')),
    is_cancel_requested boolean NOT NULL DEFAULT false,
    -- A host's crashes while running the task (engine-workers, design decision 4), and a read's counts,
    -- written in the transaction that ends it (decision 7).
    host_crash_count integer NOT NULL DEFAULT 0
        CONSTRAINT task_host_crash_count CHECK (host_crash_count >= 0),
    records_read bigint,
    records_unchanged bigint,
    records_candidate bigint,
    -- A seal task of a pushed slice runs in a host (events-and-readiness, design decision 3).
    is_hosted boolean NOT NULL DEFAULT false,
    -- Whether the task has used its one free rerun after a rejected token (B6).
    sign_in_rerun_used boolean NOT NULL DEFAULT false,
    -- The budget a task waiting for one waits for (call-budgets, design decision 8): set when the budget
    -- service parks it, cleared when it is woken, cancelled or waits for anything else. With the task's "not
    -- before", the end of the window that was full. Kept in step with the waiting reason by the code, not by a
    -- check.
    waits_for_budget text COLLATE pg_c_utf8,
    -- The task's waits for its budget in a row with no progress before them
    -- (convention 19): set to 0 by a park after progress, else counted up once a
    -- window: a park until the same end as the last one is the same wait, woken
    -- early by calls given back. A task that would wait once more without
    -- progress is failed lasting instead.
    budget_waits_without_progress integer NOT NULL DEFAULT 0,
    budget_waited_until timestamptz,
    -- The keys of the cursors a read's parked claims were at (R5-1): a claim back at
    -- one made no progress, so a cursor alternating across claims reaches the bound.
    budget_cursors_seen text[] NOT NULL DEFAULT '{}',
    -- What started the task's work: an operator by hand, an event, the scheduled poll or the full comparison.
    -- The claim takes a flow's tasks in that order (urgent-work-first; ADR 0056).
    trigger text NOT NULL DEFAULT 'poll'
        CONSTRAINT task_trigger CHECK (trigger IN ('manual', 'event', 'poll', 'comparison')),
    -- When the task was last claimed, by the database's clock: a trigger none of whose tasks was claimed
    -- for a minute gets its turn, ahead of the order.
    last_claimed_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT task_of_run FOREIGN KEY (tenant_id, run_id) REFERENCES fcon.run (tenant_id, id),
    CONSTRAINT task_waiting CHECK ((state = 'waiting') = (waiting_reason IS NOT NULL)),
    CONSTRAINT task_claimed CHECK (state <> 'claimed' OR (claim_token IS NOT NULL AND lease_ends_at IS NOT NULL)),
    -- Which references each kind takes: a plan none; a read a partition, or none; a seal its partition; a
    -- deliver its delivery, and a run only when it has one.
    CONSTRAINT task_references CHECK (
        CASE kind
            WHEN 'plan' THEN run_id IS NOT NULL AND partition_id IS NULL AND delivery_id IS NULL
            WHEN 'read' THEN run_id IS NOT NULL AND delivery_id IS NULL
            WHEN 'seal' THEN run_id IS NOT NULL AND partition_id IS NOT NULL AND delivery_id IS NULL
            ELSE delivery_id IS NOT NULL
        END
    ),
    CONSTRAINT task_of_flow FOREIGN KEY (tenant_id, flow_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT task_of_partition FOREIGN KEY (tenant_id, partition_id) REFERENCES fcon.partition (tenant_id, id),
    CONSTRAINT task_of_delivery FOREIGN KEY (tenant_id, delivery_id) REFERENCES fcon.delivery (tenant_id, id)
);

CREATE INDEX task_run_id ON fcon.task (tenant_id, run_id);
CREATE INDEX task_flow_id ON fcon.task (tenant_id, flow_id);
CREATE INDEX task_partition_id ON fcon.task (tenant_id, partition_id);
CREATE INDEX task_delivery_id ON fcon.task (tenant_id, delivery_id);

-- One open task per delivery (#42 round 3).
CREATE UNIQUE INDEX task_delivery_open ON fcon.task (tenant_id, delivery_id)
    WHERE state IN ('queued', 'claimed', 'waiting');

-- The claim's index, across tenants: the one index not led by the tenant
-- (decision 6, ADR 0027).
CREATE INDEX task_claim ON fcon.task (priority, not_before) WHERE state = 'queued';

-- The sweeper's scans across tenants (engine-core design decision 2) each get a partial index holding only
-- the rows they look for, so a sweep costs what there is to sweep, not every task or run ever made. Each
-- is led by the tenant, as convention 14 asks; the scans read the whole of their small index, whatever its
-- key.

-- Claimed tasks, for the expired leases. The lease's end is left out of the
-- key so a renewal, which moves only that, can stay a HOT update, as record
-- state's updates do (ADR 0020). The claim's count of claimed tasks per flow
-- reads it too.
CREATE INDEX task_claimed ON fcon.task (tenant_id, flow_id) WHERE state = 'claimed';

-- Tasks waiting for a predecessor: the runs queued behind another.
CREATE INDEX task_waiting_for_predecessor ON fcon.task (tenant_id, run_id)
    WHERE state = 'waiting' AND waiting_reason = 'predecessor';

-- A budget's waiters, woken together; the leader's tick reads the due ones.
CREATE INDEX task_waiting_for_budget ON fcon.task (tenant_id, waits_for_budget)
    WHERE state = 'waiting' AND waiting_reason = 'budget';

-- The reads that ended in a period, for the records they found unchanged.
CREATE INDEX task_reads_done ON fcon.task (tenant_id, updated_at) WHERE kind = 'read' AND state = 'done';
CREATE INDEX task_last_claimed ON fcon.task (tenant_id, flow_id, trigger, last_claimed_at)
    WHERE last_claimed_at IS NOT NULL;

-- One open seal task of each kind per slice, over queued and waiting: a run's and an event seal's
-- (is_hosted), and a comparison's, which waits for as long as it reads and never holds up a poll's.
CREATE UNIQUE INDEX task_seal_open_per_kind_way
    ON fcon.task (tenant_id, partition_id, is_hosted, (trigger = 'comparison'))
    WHERE kind = 'seal' AND state IN ('queued', 'waiting');

-- Rows only added: one per claim that ends with an outcome. A lost lease
-- writes none (#42 round 3).
CREATE TABLE fcon.task_attempt (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    task_id uuid NOT NULL,
    claim_token uuid NOT NULL,
    attempt integer NOT NULL,
    outcome text NOT NULL CONSTRAINT task_attempt_outcome CHECK (outcome IN ('done', 'retried', 'failed', 'cancelled')),
    error_class text CONSTRAINT task_attempt_error_class CHECK (error_class IN ('passing', 'lasting')),
    error_message text,
    started_at timestamptz NOT NULL,
    ended_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT task_attempt_of_task FOREIGN KEY (tenant_id, task_id) REFERENCES fcon.task (tenant_id, id)
);

CREATE INDEX task_attempt_task_id ON fcon.task_attempt (tenant_id, task_id);

-- Rows change: one try at a delivery, inserted running by its start, ended
-- with its outcome; the error's message is cleaned of secrets. A running
-- attempt holds a lease on the database's clock (ADR 0029), renewed with each
-- block, and names the block it started sending, committed before the
-- destination is called (the design's adversarial review, points 1 and 2).
CREATE TABLE fcon.delivery_attempt (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    delivery_id uuid NOT NULL,
    number integer NOT NULL,
    state text NOT NULL
        CONSTRAINT delivery_attempt_state CHECK (state IN ('running', 'succeeded', 'retried', 'failed', 'crashed', 'held')),
    error_kind text CONSTRAINT delivery_attempt_error_kind CHECK (error_kind IN ('passing', 'lasting')),
    error_message text,
    block_started integer,
    lease_ends_at timestamptz,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    -- Whether the attempt counts among the delivery's tries: the free rerun's
    -- does not (C5).
    is_chargeable boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT delivery_attempt_of_delivery FOREIGN KEY (tenant_id, delivery_id)
        REFERENCES fcon.delivery (tenant_id, id),
    -- Also the index on the delivery.
    CONSTRAINT delivery_attempt_number_unique UNIQUE (tenant_id, delivery_id, number),
    CONSTRAINT delivery_attempt_ended CHECK ((state = 'running') = (ended_at IS NULL))
);

-- Rows only added: a block of a delivery the destination answered for, marked
-- done once (ON CONFLICT DO NOTHING), with the key it was sent under.
CREATE TABLE fcon.delivery_block (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    delivery_id uuid NOT NULL,
    number integer NOT NULL,
    idempotency_key text COLLATE pg_c_utf8 NOT NULL,
    attempt_id uuid,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT delivery_block_of_delivery FOREIGN KEY (tenant_id, delivery_id) REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT delivery_block_of_attempt FOREIGN KEY (tenant_id, attempt_id)
        REFERENCES fcon.delivery_attempt (tenant_id, id),
    -- Also the index on the delivery.
    CONSTRAINT delivery_block_number_unique UNIQUE (tenant_id, delivery_id, number)
);

CREATE INDEX delivery_block_attempt ON fcon.delivery_block (tenant_id, attempt_id);

-- Rows only added, written in bulk (ADR 0022): per attempt and block, what was
-- sent and what the destination answered for each change, as one zstd
-- Parquet file, one day per partition like the record blocks (ADR 0023); the
-- upgrade makes the days ahead. No default partition.
CREATE TABLE fcon.delivery_answer (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    attempt_id uuid NOT NULL,
    delivery_id uuid NOT NULL,
    block_number integer NOT NULL,
    row_count integer NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (tenant_id, id, created_at),
    CONSTRAINT delivery_answer_of_attempt FOREIGN KEY (tenant_id, attempt_id)
        REFERENCES fcon.delivery_attempt (tenant_id, id),
    CONSTRAINT delivery_answer_of_delivery FOREIGN KEY (tenant_id, delivery_id)
        REFERENCES fcon.delivery (tenant_id, id)
) PARTITION BY RANGE (created_at);

CREATE INDEX delivery_answer_delivery ON fcon.delivery_answer (tenant_id, delivery_id, block_number);
CREATE INDEX delivery_answer_attempt ON fcon.delivery_answer (tenant_id, attempt_id);

-- Rows change: a record's id at a route's destination, per change_id (its key
-- and piece); none for a destination that gives none (decision 9). An
-- operator's correction goes through the store, so the audit log keeps it.
-- applied_commit keeps a late delivery from overwriting newer data.
CREATE TABLE fcon.cross_reference (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    route_id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    key text COLLATE pg_c_utf8 NOT NULL,
    change_id text COLLATE pg_c_utf8 NOT NULL,
    destination_id text,
    delivery_id uuid NOT NULL,
    applied_commit bigint NOT NULL,
    -- A cross-reference of a delete is kept, marked deleted, so a late older
    -- change never brings the record back; it keeps the value its last delivery
    -- replaced, which reversing that delivery puts back.
    is_deleted boolean NOT NULL DEFAULT false,
    prev_dest_id text,
    prev_applied_commit bigint,
    prev_delivery_id uuid,
    prev_is_deleted boolean,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT cross_reference_of_route FOREIGN KEY (tenant_id, route_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT cross_reference_of_dataset FOREIGN KEY (tenant_id, dataset_id)
        REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT cross_reference_of_delivery FOREIGN KEY (tenant_id, delivery_id)
        REFERENCES fcon.delivery (tenant_id, id),
    -- Also the index on the route.
    CONSTRAINT cross_reference_change_unique UNIQUE (tenant_id, route_id, change_id),
    CONSTRAINT cross_reference_prev_delivery FOREIGN KEY (tenant_id, prev_delivery_id)
        REFERENCES fcon.delivery (tenant_id, id)
);

CREATE INDEX cross_reference_key ON fcon.cross_reference (tenant_id, route_id, key);
CREATE INDEX cross_reference_dataset ON fcon.cross_reference (tenant_id, dataset_id);
CREATE INDEX cross_reference_delivery ON fcon.cross_reference (tenant_id, delivery_id);
CREATE INDEX cross_reference_prev_delivery ON fcon.cross_reference (tenant_id, prev_delivery_id);

-- Rows change: a hold, waiting until a caller with the approver grant
-- approves or rejects it (decision 7). A delivery's hold names its delivery;

-- a shape change's, reserved for R3.14, names its dataset alone.
CREATE TABLE fcon.hold (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    kind text NOT NULL CONSTRAINT hold_kind CHECK (kind IN ('delivery', 'records', 'shape_change')),
    route_id uuid,
    dataset_id uuid NOT NULL,
    delivery_id uuid,
    state text NOT NULL CONSTRAINT hold_state CHECK (state IN ('waiting', 'approved', 'rejected', 'withdrawn')),
    decided_by text,
    decided_at timestamptz,
    reason text,
    -- What the hold's last decision decided, in all and of each kind, written with it, so its audit
    -- record says how much was approved or rejected.
    decided_totals jsonb,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT hold_of_route FOREIGN KEY (tenant_id, route_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT hold_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT hold_of_delivery FOREIGN KEY (tenant_id, delivery_id) REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT hold_names_its_delivery CHECK (kind = 'shape_change' OR (route_id IS NOT NULL AND delivery_id IS NOT NULL)),
    CONSTRAINT hold_decided CHECK ((state = 'waiting') = (decided_at IS NULL))
);

CREATE INDEX hold_route ON fcon.hold (tenant_id, route_id);
CREATE INDEX hold_dataset ON fcon.hold (tenant_id, dataset_id);
CREATE INDEX hold_delivery ON fcon.hold (tenant_id, delivery_id);

-- The holds waiting to be decided, the list an approver reads.
CREATE INDEX hold_waiting ON fcon.hold (tenant_id, created_at) WHERE state = 'waiting';

-- The holds decided, newest first (those that wait have `hold_waiting`).
CREATE INDEX hold_created_at ON fcon.hold (tenant_id, created_at, id);

-- Rows change: a record set aside, pointing to its version, block and row,
-- never a copy; for every route when set aside at read (decision 7).
CREATE TABLE fcon.set_aside_record (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    route_id uuid,
    version_id uuid,
    block_number integer NOT NULL,
    row_index integer NOT NULL,
    key text COLLATE pg_c_utf8 NOT NULL,
    reason_kind text NOT NULL
        CONSTRAINT set_aside_record_reason_kind CHECK (
            reason_kind IN ('invalid', 'transform_error', 'refused', 'parent_missing', 'rejected', 'fetch_failed', 'skipped')
        ),
    reason text NOT NULL,
    state text NOT NULL
        CONSTRAINT set_aside_record_state CHECK (state IN ('open', 'retrying', 'resolved', 'dismissed', 'replaced')),
    delivery_id uuid,
    -- A set-aside record sent again names the delivery that sends it, beside the
    -- one that set it aside.
    released_delivery_id uuid,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT set_aside_record_of_dataset FOREIGN KEY (tenant_id, dataset_id)
        REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT set_aside_record_of_route FOREIGN KEY (tenant_id, route_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT set_aside_record_of_version FOREIGN KEY (tenant_id, version_id) REFERENCES fcon.version (tenant_id, id),
    CONSTRAINT set_aside_record_of_delivery FOREIGN KEY (tenant_id, delivery_id)
        REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT set_aside_record_released_as FOREIGN KEY (tenant_id, released_delivery_id)
        REFERENCES fcon.delivery (tenant_id, id)
);

CREATE INDEX set_aside_record_dataset ON fcon.set_aside_record (tenant_id, dataset_id, key);
CREATE INDEX set_aside_record_route ON fcon.set_aside_record (tenant_id, route_id, key);
CREATE INDEX set_aside_record_version ON fcon.set_aside_record (tenant_id, version_id);
CREATE INDEX set_aside_record_delivery ON fcon.set_aside_record (tenant_id, delivery_id);
CREATE INDEX set_aside_record_released ON fcon.set_aside_record (tenant_id, released_delivery_id);

-- A route holds at most one open set-aside row per key (round 12); a record
-- with no route counts as one route of its own.
CREATE UNIQUE INDEX set_aside_record_one_open ON fcon.set_aside_record
    (tenant_id, coalesce(route_id, '00000000-0000-0000-0000-000000000000'::uuid), key)
    WHERE state = 'open';

-- A route's set-aside records, newest first, and every open one.
CREATE INDEX set_aside_record_route_created_at ON fcon.set_aside_record (tenant_id, route_id, created_at, id);
CREATE INDEX set_aside_record_open ON fcon.set_aside_record (tenant_id, route_id) WHERE state = 'open';

-- Rows change: one row, the product's, so no tenant (scheduler, design decisions 1 and 2; ADR 0035). The
-- server that takes the leader lock raises term and names itself (host:pid) and since when; every decision
-- the scheduler writes first reads the row at its term, so a leader whose term has passed writes nothing.
-- Only fcon_server.engine.leader writes it, with no audit record.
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

-- Rows change: lookup pins (route-transforms, design decision 4). The first lookup of a dataset by a
-- delivery or by a read fixes the dataset's last commit number: one row per (owner, dataset), written with
-- ON CONFLICT DO NOTHING and read back, so retries and racing attempts get the same number. The owner is a
-- delivery, or a read, whose versions carry its id (`version.read_id`). The snapshot pin keeps that state
-- readable; it is let go, and its column emptied, when the delivery ends (applied, skipped, superseded,
-- reversed or lost) or the read is sealed. The row is kept: it says what the delivery or the version
-- looked up.
CREATE TABLE fcon.lookup_pin (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    delivery_id uuid,
    read_id uuid,
    dataset_id uuid NOT NULL,
    commit_number bigint NOT NULL,
    snapshot_pin_id uuid,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT lookup_pin_one_owner CHECK (num_nonnulls(delivery_id, read_id) = 1),
    CONSTRAINT lookup_pin_of_delivery FOREIGN KEY (tenant_id, delivery_id) REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT lookup_pin_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT lookup_pin_snapshot_pin FOREIGN KEY (tenant_id, snapshot_pin_id)
        REFERENCES fcon.snapshot_pin (tenant_id, id),
    CONSTRAINT lookup_pin_one_per_delivery UNIQUE (tenant_id, delivery_id, dataset_id),
    CONSTRAINT lookup_pin_one_per_read UNIQUE (tenant_id, read_id, dataset_id)
);

CREATE INDEX lookup_pin_dataset ON fcon.lookup_pin (tenant_id, dataset_id);
CREATE INDEX lookup_pin_snapshot_pin ON fcon.lookup_pin (tenant_id, snapshot_pin_id);

-- A connection's values (connection-secrets, design decision 8). A connection is a name the code gives (a
-- connector's `connection`), not a row: values of a name the code no longer uses are kept. The rules on
-- names and values live in fcon_server.connections.

-- Rows change: an operator's value of one setting of one connection, as text;

-- null once cleared, never deleted, as fcon.operator_setting.
CREATE TABLE fcon.connection_setting (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connection_setting_connection_rule CHECK (connection ~ '^[a-z][a-z0-9-]{0,63}$'),
    setting text COLLATE pg_c_utf8 NOT NULL,
    value text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_setting_unique UNIQUE (tenant_id, connection, setting)
);

-- Rows change: one secret of one connection, sealed with AES-256-GCM under
-- FCON_ENCRYPTION_KEY (ADR 0036): the nonce, then the ciphertext and its tag.
-- key_id tells which key sealed it. Never removed (design non-goals).
CREATE TABLE fcon.connection_secret (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connection_secret_connection_rule CHECK (connection ~ '^[a-z][a-z0-9-]{0,63}$'),
    secret text COLLATE pg_c_utf8 NOT NULL,
    sealed bytea NOT NULL,
    key_id text COLLATE pg_c_utf8 NOT NULL,
    -- The fingerprint of the token and base addresses a sign-in secret was saved under; a secret saved under
    -- others is refused before any call (C1). Null for a secret that is no sign-in's.
    addresses_fingerprint text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_secret_unique UNIQUE (tenant_id, connection, secret)
);

-- Rows only added: one test of one connection, OK or the reason it failed;

-- the last one by created_at is shown with the connection.
CREATE TABLE fcon.connection_test (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL,
    is_ok boolean NOT NULL,
    reason text,
    -- A connection's test of a connector package's connection: the self-check's
    -- lines (a side, a stream, an operation or a warning, each with its outcome
    -- and its reason, masked), as a JSON array. Null for a test that has none.
    lines jsonb,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_test_reason CHECK (is_ok = (reason IS NULL))
);

CREATE INDEX connection_test_connection ON fcon.connection_test (tenant_id, connection, created_at);

-- Rows only added: one per line a task's package logged, already masked, written set-based by the worker
-- without an audit record (basic-dashboard, design decision 1; ADR 0037). run_id is the task's run, none
-- for a deliver task outside a run; attempt is the number of the attempt that logged it. Ordered by
-- logged_at, then id (UUIDv7).
CREATE TABLE fcon.task_log_line (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid,
    attempt integer NOT NULL CONSTRAINT task_log_line_attempt CHECK (attempt >= 0),
    logged_at timestamptz NOT NULL,
    level text NOT NULL CONSTRAINT task_log_line_level
        CHECK (level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')),
    logger text NOT NULL,
    message text NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT task_log_line_of_task FOREIGN KEY (tenant_id, task_id) REFERENCES fcon.task (tenant_id, id),
    CONSTRAINT task_log_line_of_run FOREIGN KEY (tenant_id, run_id) REFERENCES fcon.run (tenant_id, id)
);

-- A task's log and a run's whole log, each in the order written, paged by key.
CREATE INDEX task_log_line_task ON fcon.task_log_line (tenant_id, task_id, logged_at, id);
CREATE INDEX task_log_line_run ON fcon.task_log_line (tenant_id, run_id, logged_at, id);

-- Rows change: one test of one connection asked for by a person on its page (run-actions, design decision
-- 3), to be run by a worker hosting `package` at `version`, a package version that uses the connection.
-- Queued, then claimed by a worker (its token and a lease by the database's clock, ADR 0029; a lease that
-- ran out is claimed again), then done; its outcome is the connection's last test (fcon.connection_test).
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

-- Rows change, the engine's own work: each event id taken, once per dataset
-- (design decision 1; point 8). Inserted before its event with ON CONFLICT DO
-- NOTHING; an id already there counts a repeat.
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
CREATE INDEX readiness_period_starts_at ON fcon.readiness_period (tenant_id, starts_at, id);

-- Rows only added: a connector package that a package version's code binds, as its definitions file lists
-- it (`connector_packages`; connector-packages, design decisions 5 and 6; ADR 0041): its distribution's name
-- and installed version, and the whole item (display name, capabilities, streams, operations) as
-- `description`. Written with the package version's recording, in its transaction; a package version lists
-- a package once.
CREATE TABLE fcon.connector_package_use (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package_version_id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connector_package_use_name_rule CHECK (name ~ '^[a-z][a-z0-9-]{0,63}$'),
    version text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connector_package_use_version_rule CHECK (char_length(version) BETWEEN 1 AND 64),
    description jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connector_package_use_once UNIQUE (tenant_id, package_version_id, name),
    CONSTRAINT connector_package_use_of_version FOREIGN KEY (tenant_id, package_version_id)
        REFERENCES fcon.package_version (tenant_id, id)
);

-- The package registry (package-registry, design decisions 3 to 8; ADR 0045). The rules on names, versions,
-- sizes and states live in fcon_server.registry. Every file is kept once per tenant: nothing is shared
-- across tenants (#64 round 1).

-- Rows change: one file of the registry, a package file or a library's wheel,
-- keyed by its SHA-256. Incomplete while its chunks are written, then complete
-- with its size; the sweeper removes one left incomplete for a day.
CREATE TABLE fcon.stored_file (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    sha256 text COLLATE pg_c_utf8 NOT NULL CONSTRAINT stored_file_sha256_rule CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size bigint NOT NULL CONSTRAINT stored_file_size_rule CHECK (size >= 0),
    is_complete boolean NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, sha256)
);

-- The sweeper's scan of files left incomplete reads only those.
CREATE INDEX stored_file_incomplete ON fcon.stored_file (tenant_id, updated_at) WHERE NOT is_complete;

-- Rows only added: a stored file's bytes, in chunks of at most 1 MB numbered
-- from 0. Written set-based through plain SQL, never audited, so the audit log
-- never holds a file's contents (ADR 0045). Removed with their file.
CREATE TABLE fcon.stored_file_chunk (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    sha256 text COLLATE pg_c_utf8 NOT NULL,
    number integer NOT NULL CONSTRAINT stored_file_chunk_number_rule CHECK (number >= 0),
    data bytea NOT NULL CONSTRAINT stored_file_chunk_data_rule CHECK (octet_length(data) BETWEEN 1 AND 1048576),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, sha256, number),
    CONSTRAINT stored_file_chunk_of_file FOREIGN KEY (tenant_id, sha256)
        REFERENCES fcon.stored_file (tenant_id, sha256)
);

-- A wheel or a package file is compressed already: Postgres keeps the chunks
-- out of line without trying to compress them again.
ALTER TABLE fcon.stored_file_chunk ALTER COLUMN data SET STORAGE EXTERNAL;

-- Rows only added: a package of the registry, by its name.
CREATE TABLE fcon.package (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT package_name_rule CHECK (name ~ '^[a-z][a-z0-9-]{0,63}$'),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT package_name_unique UNIQUE (tenant_id, name)
);

-- Rows change: one published version of a package, with the checksum of its file. A version number, once
-- published, stays taken. Its summary and contract come from the file's manifest, so an incomplete version
-- has none yet. The rate of publishes counts a creator's rows of the last hour.
CREATE TABLE fcon.published_version (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package_id uuid NOT NULL,
    version text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT published_version_version_rule CHECK (char_length(version) BETWEEN 1 AND 64),
    checksum text COLLATE pg_c_utf8 NOT NULL,
    summary text,
    contract integer,
    state text NOT NULL CONSTRAINT published_version_state CHECK (
        state IN ('incomplete', 'published', 'installing', 'installed', 'refused', 'withdrawn')
    ),
    refused_because text,
    published_at timestamptz,
    -- When the version was installed; null when it is not (never installed, or uninstalled). A withdrawn
    -- version can still be installed (#64 point 7), so the state alone does not say it.
    installed_at timestamptz,
    -- When a switch to the version first took effect: the version has served here, so a switch may go back to
    -- it (package-switch, design decision 1; R2.21). Null for a version never switched on.
    first_served_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT published_version_unique UNIQUE (tenant_id, package_id, version),
    CONSTRAINT published_version_of_package FOREIGN KEY (tenant_id, package_id)
        REFERENCES fcon.package (tenant_id, id),
    CONSTRAINT published_version_file FOREIGN KEY (tenant_id, checksum)
        REFERENCES fcon.stored_file (tenant_id, sha256),
    CONSTRAINT published_version_described CHECK (
        state = 'incomplete' OR (summary IS NOT NULL AND contract IS NOT NULL AND published_at IS NOT NULL)
    )
);

CREATE INDEX published_version_checksum ON fcon.published_version (tenant_id, checksum);

-- The sweeper's scan of versions left incomplete reads only those.
CREATE INDEX published_version_incomplete ON fcon.published_version (tenant_id, updated_at)
    WHERE state = 'incomplete';

-- Rows only added: a library's wheel kept in the registry, stored once per
-- tenant whichever version pins it, with the name and version the lock gives.
CREATE TABLE fcon.package_library (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    sha256 text COLLATE pg_c_utf8 NOT NULL,
    filename text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT package_library_filename_rule CHECK (char_length(filename) BETWEEN 1 AND 255),
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT package_library_name_rule CHECK (char_length(name) BETWEEN 1 AND 255),
    version text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT package_library_version_rule CHECK (char_length(version) BETWEEN 1 AND 255),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, sha256),
    CONSTRAINT package_library_file FOREIGN KEY (tenant_id, sha256) REFERENCES fcon.stored_file (tenant_id, sha256)
);

-- Rows only added: a library wheel a published version's lock pins.
CREATE TABLE fcon.published_version_library (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    version_id uuid NOT NULL,
    library_sha256 text COLLATE pg_c_utf8 NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, version_id, library_sha256),
    CONSTRAINT published_version_library_of_version FOREIGN KEY (tenant_id, version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT published_version_library_library FOREIGN KEY (tenant_id, library_sha256)
        REFERENCES fcon.package_library (tenant_id, sha256)
);

CREATE INDEX published_version_library_library ON fcon.published_version_library (tenant_id, library_sha256);

-- Rows change: a package index the tenant's libraries are fetched from, in
-- order of position. The password, if any, is sealed under
-- FCON_ENCRYPTION_KEY as a connection's secrets are (ADR 0036): the key id
-- tells which key sealed it. Never shown again. With no row, PyPI.
CREATE TABLE fcon.package_index (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    url text COLLATE pg_c_utf8 NOT NULL CONSTRAINT package_index_url_rule CHECK (char_length(url) BETWEEN 1 AND 2000),
    position integer NOT NULL,
    username text,
    password bytea,
    password_key_id text COLLATE pg_c_utf8,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT package_index_url_unique UNIQUE (tenant_id, url),
    CONSTRAINT package_index_password_key CHECK ((password IS NULL) = (password_key_id IS NULL))
);

-- Rows change: the tenant's registry limits, null meaning the default (a
-- 500 MB file, a 10 GB registry, 20 publishes an hour). Its row is also the
-- lock the quota is checked under.
CREATE TABLE fcon.registry_limit (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    file_bytes bigint CONSTRAINT registry_limit_file_rule CHECK (file_bytes > 0),
    quota_bytes bigint CONSTRAINT registry_limit_quota_rule CHECK (quota_bytes > 0),
    publishes_per_hour integer CONSTRAINT registry_limit_rate_rule CHECK (publishes_per_hour > 0),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id)
);

-- Each publish that passed the rate check, refused or not, so the rate counts attempts
-- (review round 1): a cut-off or refused upload still took the server's time and disk.
CREATE TABLE fcon.publish_attempt (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id)
);

CREATE INDEX publish_attempt_creator ON fcon.publish_attempt (tenant_id, created_by, created_at);

-- Rows change: the time each dataset's source said no more data before it will come (webhooks, design
-- decision 7; R3.19), one row per dataset, only ever moved forward, in the seal of a read whose blocks said
-- it. Readiness counts the dataset read through every period that ends by then.
CREATE TABLE fcon.dataset_closure (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    dataset_id uuid NOT NULL,
    closed_through timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, dataset_id)
);

-- Rows change: one install of a version asked for by an operator. Queued,
-- claimed by any worker (its token and a lease by the database's clock, ADR
-- 0029; a lease that ran out is claimed again, each claim counted in tries),
-- answered by the worker (the load check's output, at most 1 MB, or the
-- refusal of its own check), then done once the server has checked the answer
-- and recorded the outcome on the version. The worker's claim and the
-- sweeper's scan of answered requests read across tenants (ADR 0030).
CREATE TABLE fcon.install_request (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    version_id uuid NOT NULL,
    state text NOT NULL CONSTRAINT install_request_state CHECK (state IN ('queued', 'claimed', 'answered', 'done')),
    tries integer NOT NULL DEFAULT 0 CONSTRAINT install_request_tries_rule CHECK (tries >= 0),
    claim_token uuid,
    lease_ends_at timestamptz,
    answer bytea CONSTRAINT install_request_answer_rule CHECK (octet_length(answer) <= 1000000),
    refused_check text CONSTRAINT install_request_refused_check CHECK (refused_check IN ('load', 'environment')),
    refused_problem text,
    refused_fix text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT install_request_of_version FOREIGN KEY (tenant_id, version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT install_request_claim CHECK ((state = 'claimed') = (claim_token IS NOT NULL AND lease_ends_at IS NOT NULL)),
    CONSTRAINT install_request_refusal CHECK (
        (refused_check IS NULL) = (refused_problem IS NULL) AND (refused_check IS NULL) = (refused_fix IS NULL)
    ),
    CONSTRAINT install_request_answered CHECK (
        state <> 'answered' OR (answer IS NULL) <> (refused_check IS NULL)
    )
);

-- At most one open install per version: a second install finds it (written
-- ON CONFLICT DO NOTHING). Small, as only open requests are in it, so the
-- worker's claim and the sweeper's scan read it too.
CREATE UNIQUE INDEX install_request_open ON fcon.install_request (tenant_id, version_id)
    WHERE state <> 'done';

-- Every request of a version, done ones too, for the latest's outcome.
CREATE INDEX install_request_version ON fcon.install_request (tenant_id, version_id, created_at);

-- Rows change: one per package of the tenant, made at its first switch. The switched-on version
-- (null until a first switch takes effect), and a switch in progress: its target, when it was
-- asked for, the starts that failed (from any worker), the last start's error, and whether it is
-- switching or failed after ten failed starts. Every write is at the row version read (#64 round 1).
CREATE TABLE fcon.package_state (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package_id uuid NOT NULL,
    live_version_id uuid,
    target_version_id uuid,
    state text NOT NULL CONSTRAINT package_state_state CHECK (state IN ('none', 'switching', 'failed')),
    started_at timestamptz,
    failed_starts integer NOT NULL DEFAULT 0 CONSTRAINT package_state_failed_starts_rule CHECK (failed_starts >= 0),
    last_error text CONSTRAINT package_state_last_error_rule CHECK (char_length(last_error) <= 1000),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT package_state_unique UNIQUE (tenant_id, package_id),
    CONSTRAINT package_state_of_package FOREIGN KEY (tenant_id, package_id) REFERENCES fcon.package (tenant_id, id),
    CONSTRAINT package_state_live FOREIGN KEY (tenant_id, live_version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT package_state_target FOREIGN KEY (tenant_id, target_version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT package_state_switch CHECK (
        (state = 'none') = (target_version_id IS NULL) AND (state = 'none') = (started_at IS NULL)
    )
);

CREATE INDEX package_state_live ON fcon.package_state (tenant_id, live_version_id);
CREATE INDEX package_state_target ON fcon.package_state (tenant_id, target_version_id);

-- OAuth2 tokens shared across workers (oauth2-tokens, design decisions 4, 8 and 9; ADR 0044). The rules on
-- tokens live in fcon_server.connections.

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
        'invalid_request', 'refused', 'rejected', 'short_lived', 'address', 'not_set', 'other_address'
    )),
    paused_until timestamptz,
    paused_token_id uuid,
    -- The grant a side's new refresh token, the one the system gave, was given under (design decision 4; issue
    -- 88, A4): a package version that signs the side in by another grant drops it, so the operator's refresh
    -- token is signed in with again.
    refresh_grant text COLLATE pg_c_utf8
    CONSTRAINT connection_token_refresh_grant CHECK (refresh_grant IN ('refresh_token', 'client_credentials')),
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

-- Call budgets (call-budgets, design decisions 2, 3 and 8; ADR 0048). The rules on names and numbers live
-- in fcon_server.budgets.

-- Rows change: an operator's limits of one budget, a name the code gives on a
-- dataset or a route. Each limit is optional (null: no limit over that
-- window); the reserved share is the whole percent of each limit kept for
-- high-priority work. Written through the store's helpers, so each change is
-- audited with its reason. Cleared to nulls, never deleted.
CREATE TABLE fcon.budget (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT budget_name_rule CHECK (name ~ '^[a-z][a-z0-9-]{0,63}$'),
    per_second integer CONSTRAINT budget_per_second CHECK (per_second > 0),
    per_minute integer CONSTRAINT budget_per_minute CHECK (per_minute > 0),
    per_hour integer CONSTRAINT budget_per_hour CHECK (per_hour > 0),
    per_day integer CONSTRAINT budget_per_day CHECK (per_day > 0),
    reserved_percent integer NOT NULL DEFAULT 0
        CONSTRAINT budget_reserved_percent CHECK (reserved_percent BETWEEN 0 AND 90),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT budget_name_unique UNIQUE (tenant_id, name)
);

-- Rows change: the calls one budget has used in its current window of one
-- length, its start by the database's clock, aligned to the epoch (ADR 0029).
-- A row whose start is behind the current one is reset by the next take.
-- Written by fcon_server.budgets alone, stamped, without an audit record
-- (ADR 0048); locked in the order tenant, budget, length. A budget needs no
-- row of fcon.budget to be counted: its day window always is.
CREATE TABLE fcon.budget_window (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    budget text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT budget_window_budget_rule CHECK (budget ~ '^[a-z][a-z0-9-]{0,63}$'),
    length text NOT NULL CONSTRAINT budget_window_length CHECK (length IN ('second', 'minute', 'hour', 'day')),
    window_start timestamptz NOT NULL,
    used integer NOT NULL DEFAULT 0 CONSTRAINT budget_window_used CHECK (used >= 0),
    -- Of the window's used calls, those of urgent work (started by hand or by an event), so neither urgent
    -- nor scheduled work takes the share kept for the other.
    used_urgent integer NOT NULL DEFAULT 0
        CONSTRAINT budget_window_used_urgent CHECK (used_urgent >= 0),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT budget_window_unique UNIQUE (tenant_id, budget, length)
);

-- Rows only added, then deleted, written in bulk and never audited (ADRs 0022 and 0049): the changes of a
-- delivery's block that wait for approval (approval-gate, design decisions 2, 3 and 7), each as it would be
-- sent, with what the destination had and why it waits, as one zstd Parquet file.
-- Not split by day, unlike the delivery answers: a hold never times out, and a block goes only once each of
-- its changes is rejected or replaced, or its delivery has ended for good. So any day may hold a block still
-- needed and could never be dropped whole; blocks are deleted one by one. A block of a delivery may be kept
-- twice, when what is left of it is judged again under a new policy.
CREATE TABLE fcon.kept_change_block (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    delivery_id uuid NOT NULL,
    block_number integer NOT NULL,
    row_count integer NOT NULL,
    data bytea NOT NULL,
    -- How many changes of each kind the block holds, as an approval would send them: new where the destination
    -- lacks the record as far as known, deletes (one a slice's replacement leaves out included), and updates
    -- otherwise. A delete the destination skips is none of them. An approver may approve every page of a hold
    -- unseen, so every page, the decision's confirmation and its audit record give these totals without reading
    -- what is kept (decision 9; the owner, 24-Dec-2026).
    new_count integer NOT NULL DEFAULT 0,
    update_count integer NOT NULL DEFAULT 0,
    delete_count integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT kept_change_block_of_delivery FOREIGN KEY (tenant_id, delivery_id)
        REFERENCES fcon.delivery (tenant_id, id)
);

CREATE INDEX kept_change_block_delivery ON fcon.kept_change_block (tenant_id, delivery_id, block_number);

-- Rows change: a record taken out of its delivery, waiting for approval (its
-- hold) or for its parent on the parent's route (decision 8).
CREATE TABLE fcon.waiting_record (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    route_id uuid NOT NULL,
    delivery_id uuid NOT NULL,
    version_id uuid,
    block_number integer NOT NULL,
    row_index integer NOT NULL,
    key text COLLATE pg_c_utf8 NOT NULL,
    waits_for text NOT NULL CONSTRAINT waiting_record_waits_for CHECK (waits_for IN ('approval', 'parent', 'earlier')),
    hold_id uuid,
    parent_key text COLLATE pg_c_utf8,
    parent_route_id uuid,
    state text NOT NULL CONSTRAINT waiting_record_state
        CHECK (state IN ('waiting', 'released', 'set_aside', 'replaced', 'rejected')),
    released_delivery_id uuid,
    -- A record waiting for approval, one row per change (a split record waits as several): the name of
    -- the rule that holds it, the digest of its group's value, and the block and row that keep it. The
    -- values that matched are in the block, never here, since these rows are audited. The row outlives
    -- its block. All null for a record waiting for its parent, and for a delivery held with nothing kept.
    rule text,
    group_digest text COLLATE pg_c_utf8,
    change_id text COLLATE pg_c_utf8,
    kept_block_id uuid,
    kept_row integer,
    -- A later change of a record or a group that waits for approval waits behind it (decision 7): it
    -- waits for `earlier`, with the digest of the group it is behind, if it is one, and points to its
    -- record in its version, since it is shaped and judged only once the one in front is decided.
    -- A record sent again may have to wait again: `origin_delivery_id` is then the delivery it first came
    -- in, whose slice it is read from when it has no version. The delivery that took it out is
    -- `delivery_id`, as for every waiting record.
    origin_delivery_id uuid,
    -- The kind of a change waiting for approval, as above; null for a record waiting for its parent or
    -- for an earlier change, which waits for no approval.
    change_kind text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT waiting_record_of_route FOREIGN KEY (tenant_id, route_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT waiting_record_of_delivery FOREIGN KEY (tenant_id, delivery_id)
        REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT waiting_record_of_version FOREIGN KEY (tenant_id, version_id) REFERENCES fcon.version (tenant_id, id),
    CONSTRAINT waiting_record_of_hold FOREIGN KEY (tenant_id, hold_id) REFERENCES fcon.hold (tenant_id, id),
    CONSTRAINT waiting_record_of_parent_route FOREIGN KEY (tenant_id, parent_route_id)
        REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT waiting_record_released_as FOREIGN KEY (tenant_id, released_delivery_id)
        REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT waiting_record_kept_block FOREIGN KEY (tenant_id, kept_block_id)
        REFERENCES fcon.kept_change_block (tenant_id, id) ON DELETE SET NULL (kept_block_id),
    CONSTRAINT waiting_record_kept_row CHECK (kept_block_id IS NULL OR kept_row IS NOT NULL),
    CONSTRAINT waiting_record_of_origin FOREIGN KEY (tenant_id, origin_delivery_id)
        REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT waiting_record_waits_for_what CHECK (
        CASE waits_for
            WHEN 'approval' THEN hold_id IS NOT NULL
            WHEN 'parent' THEN parent_key IS NOT NULL AND parent_route_id IS NOT NULL
            ELSE true
        END
    ),
    CONSTRAINT waiting_record_change_kind CHECK (change_kind IN ('new', 'update', 'delete'))
);

CREATE INDEX waiting_record_route ON fcon.waiting_record (tenant_id, route_id, key);
CREATE INDEX waiting_record_delivery ON fcon.waiting_record (tenant_id, delivery_id);
CREATE INDEX waiting_record_version ON fcon.waiting_record (tenant_id, version_id);
CREATE INDEX waiting_record_hold ON fcon.waiting_record (tenant_id, hold_id);

-- The children a parent's applied keys release.
CREATE INDEX waiting_record_parent ON fcon.waiting_record (tenant_id, parent_route_id, parent_key);
CREATE INDEX waiting_record_released ON fcon.waiting_record (tenant_id, released_delivery_id);
CREATE INDEX waiting_record_kept_block_id ON fcon.waiting_record (tenant_id, kept_block_id);

-- A resumed attempt never holds a change twice: ON CONFLICT DO NOTHING.
CREATE UNIQUE INDEX waiting_record_change_waits_once ON fcon.waiting_record (tenant_id, delivery_id, change_id)
    WHERE state = 'waiting';
CREATE INDEX waiting_record_origin ON fcon.waiting_record (tenant_id, origin_delivery_id);

-- Rows never change: one sync an operator asked for, of a dataset, its ids in the order given, and whether
-- it is a force push, with its reason (sync-by-id, design decisions 2 to 4, § Data; ADR 0060). Written
-- through the store's helpers, so the audit log keeps who asked for which ids. Its id is made when the form
-- is drawn, so a form sent twice stores one (design decision 5).
CREATE TABLE fcon.sync_request (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    keys text[] COLLATE pg_c_utf8 NOT NULL,
    is_force boolean NOT NULL,
    reason text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT sync_request_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT sync_request_force_has_reason CHECK (NOT is_force OR reason IS NOT NULL)
);

-- A dataset's recent syncs, newest first.
CREATE INDEX sync_request_dataset ON fcon.sync_request (tenant_id, dataset_id, created_at);

-- Rows change, the engine's own work, without an audit record (ADR 0030): one row per event taken
-- (events-and-readiness, design decision 1; ADR 0038). Its slice is the key's hash bucket; a full event's
-- payload is the record (none when it says the record was deleted), a trigger event only names its key. The
-- envelope (event_id to correlation_id) is kept apart from the record. A claim adds a token and an expiry; a
-- fetch that failed adds tries and a "not before"; a sealed event names its version. One day per partition,
-- made ahead by the upgrade, like record blocks (ADR 0023). No default partition.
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
    -- Each event of a sync names it, and is claimed ahead of the others in its slice. Every event keeps
    -- its answer, written from the record's state by the statement that marks it done (decision 3).
    sync_request_id uuid,
    outcome text
        CONSTRAINT inbox_event_outcome CHECK (outcome IN ('changed', 'unchanged', 'deleted', 'not_found')),
    PRIMARY KEY (tenant_id, id, created_at),
    CONSTRAINT inbox_event_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT inbox_event_of_partition FOREIGN KEY (tenant_id, partition_id) REFERENCES fcon.partition (tenant_id, id),
    CONSTRAINT inbox_event_of_version FOREIGN KEY (tenant_id, version_id) REFERENCES fcon.version (tenant_id, id),
    CONSTRAINT inbox_event_full_or_trigger CHECK (kind = 'full' OR (payload IS NULL AND NOT is_deleted)),
    CONSTRAINT inbox_event_of_sync_request FOREIGN KEY (tenant_id, sync_request_id)
        REFERENCES fcon.sync_request (tenant_id, id)
) PARTITION BY RANGE (created_at);

-- The claim: a slice's waiting events, by key, the source's order, then the order stored.
CREATE INDEX inbox_event_waiting ON fcon.inbox_event (tenant_id, partition_id, key, sequence, created_at, id)
    WHERE state = 'waiting';
CREATE INDEX inbox_event_partition ON fcon.inbox_event (tenant_id, partition_id);

-- Readiness's quiet time: the dataset's latest event.
CREATE INDEX inbox_event_dataset ON fcon.inbox_event (tenant_id, dataset_id, created_at);
CREATE INDEX inbox_event_version ON fcon.inbox_event (tenant_id, version_id);
CREATE INDEX inbox_event_sync_request ON fcon.inbox_event (tenant_id, sync_request_id)
    WHERE sync_request_id IS NOT NULL;

-- Rows never change: a route a force push goes to, one row per route ticked.
CREATE TABLE fcon.sync_route (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    sync_request_id uuid NOT NULL,
    route_id uuid NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT sync_route_of_request FOREIGN KEY (tenant_id, sync_request_id)
        REFERENCES fcon.sync_request (tenant_id, id),
    CONSTRAINT sync_route_of_route FOREIGN KEY (tenant_id, route_id) REFERENCES fcon.catalog_entry (tenant_id, id)
);

CREATE INDEX sync_route_request ON fcon.sync_route (tenant_id, sync_request_id);
CREATE INDEX sync_route_route ON fcon.sync_route (tenant_id, route_id);

-- Rows never change: a key a forced delivery sends, at most 100 per delivery, and the force push it
-- answers, whose answers page names the routes it went to. Each key's copy is read when it is sent,
-- from the version that last changed the record.
CREATE TABLE fcon.forced_record (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    delivery_id uuid NOT NULL,
    sync_request_id uuid NOT NULL,
    key text COLLATE pg_c_utf8 NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT forced_record_of_delivery FOREIGN KEY (tenant_id, delivery_id) REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT forced_record_of_sync_request FOREIGN KEY (tenant_id, sync_request_id)
        REFERENCES fcon.sync_request (tenant_id, id)
);

CREATE INDEX forced_record_delivery ON fcon.forced_record (tenant_id, delivery_id);
CREATE INDEX forced_record_sync_request ON fcon.forced_record (tenant_id, sync_request_id, key);
