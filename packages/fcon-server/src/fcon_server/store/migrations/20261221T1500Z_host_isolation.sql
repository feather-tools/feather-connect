-- How a worker runs its package hosts (host-isolation, design decision 7). Expand-only: one
-- optional column, which the previous release ignores and leaves empty.

-- Written once, when the worker's row is added at its start: isolated (each host a user of the
-- image's pool), unisolated (a pool, but FCON_HOSTS_UNISOLATED on) or development (no pool).
-- Null for a worker of an earlier release. It never changes in a worker's life, so the heartbeat
-- that keeps the row live reports it.
ALTER TABLE fcon.worker ADD COLUMN isolation text
    CONSTRAINT worker_isolation CHECK (isolation IN ('isolated', 'unisolated', 'development'));
