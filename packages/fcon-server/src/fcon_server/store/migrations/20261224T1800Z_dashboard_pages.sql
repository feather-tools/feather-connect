-- What the dashboard's pages by subject read by, and when a token was last used (dashboard-pages). Only adds.

-- When the token was last used, written at most once an hour; null for one never used.
ALTER TABLE fcon.api_token
    ADD COLUMN last_used_at timestamptz;

-- A route's deliveries, newest first, and its failed, held and waiting ones; a period's deliveries.
CREATE INDEX delivery_route_created_at ON fcon.delivery (tenant_id, route_id, created_at, id);
CREATE INDEX delivery_open ON fcon.delivery (tenant_id, route_id, state)
    WHERE state IN ('waiting', 'applying', 'held', 'failed', 'reversing');
CREATE INDEX delivery_created_at ON fcon.delivery (tenant_id, created_at);

-- A route's set-aside records, newest first, and every open one.
CREATE INDEX set_aside_record_route_created_at ON fcon.set_aside_record (tenant_id, route_id, created_at, id);
CREATE INDEX set_aside_record_open ON fcon.set_aside_record (tenant_id, route_id) WHERE state = 'open';

-- The versions a period's record counts are of.
CREATE INDEX version_sealed_at ON fcon.version (tenant_id, sealed_at) WHERE sealed_at IS NOT NULL;

-- The holds decided, newest first (those that wait have `hold_waiting`).
CREATE INDEX hold_created_at ON fcon.hold (tenant_id, created_at, id);

-- The audit log, newest first: one person's or token's, and everyone's but the system's own.
CREATE INDEX audit_created_by ON fcon.audit (tenant_id, created_by, id);
CREATE INDEX audit_people ON fcon.audit (tenant_id, id) WHERE created_by NOT LIKE 'system:%';

-- The reads that ended in a period, for the records they found unchanged; and the readiness periods, newest first.
CREATE INDEX task_reads_done ON fcon.task (tenant_id, updated_at) WHERE kind = 'read' AND state = 'done';
CREATE INDEX readiness_period_starts_at ON fcon.readiness_period (tenant_id, starts_at, id);
