-- Sync by id and force push (sync-by-id, design decisions 2 to 4, § Data; ADR 0060).
-- Expand-only: three new tables, optional columns, and the delivery's kind widened as the approval
-- gate's migration widened its content. The previous release ignores all of it.

-- Rows never change: one sync an operator asked for, of a dataset, its ids in the order given, and
-- whether it is a force push, with its reason. Written through the store's helpers, so the audit
-- log keeps who asked for which ids. Its id is made when the form is drawn, so a form sent twice
-- stores one (design decision 5).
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

-- Each event of a sync names it, and is claimed ahead of the others in its slice. Every event keeps
-- its answer, written from the record's state by the statement that marks it done (decision 3).
ALTER TABLE fcon.inbox_event
    ADD COLUMN sync_request_id uuid,
    ADD COLUMN outcome text
        CONSTRAINT inbox_event_outcome CHECK (outcome IN ('changed', 'unchanged', 'deleted', 'not_found')),
    ADD CONSTRAINT inbox_event_of_sync_request FOREIGN KEY (tenant_id, sync_request_id)
        REFERENCES fcon.sync_request (tenant_id, id);

CREATE INDEX inbox_event_sync_request ON fcon.inbox_event (tenant_id, sync_request_id)
    WHERE sync_request_id IS NOT NULL;

-- A forced delivery sends again records a force push found unchanged, to the routes ticked
-- (decision 4).
ALTER TABLE fcon.delivery
    DROP CONSTRAINT delivery_kind,
    ADD CONSTRAINT delivery_kind
        CHECK (kind IN ('live', 'starting', 'catch_up', 'moved_out', 'replay', 'released', 'forced'));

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
