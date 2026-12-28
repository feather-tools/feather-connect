-- A comparison is a run of its own (several-triggers, design decisions 2 and 3; ADR 0061 point 3).
--
-- The scheduler starts a dataset's full comparison from the dataset's own schedule, as a run marked
-- `is_comparison`, beside the poll's runs. So the scheduled-run key and the rule of one open seal task
-- of each kind per slice each take whether the work is a comparison: a comparison due at a poll's
-- minute gets a run, and its seal, queued for as long as it reads, never holds up a poll's seal.
--
-- The two old indexes are dropped here, a removal convention 15 defers, as 20261213T1300Z and
-- 20261226T1800Z did: it is safe now because it removes no data and loosens nothing the previous
-- release relies on. Its runs all have the new column's default and its seal tasks no comparison
-- trigger, so the wider keys keep its rows unique as before; its ON CONFLICT DO NOTHING names no index.
ALTER TABLE fcon.run ADD COLUMN is_comparison boolean NOT NULL DEFAULT false;

CREATE UNIQUE INDEX run_scheduled_slice_way
    ON fcon.run (tenant_id, flow_id, (coalesce(slice, '{}'::jsonb)), is_comparison, scheduled_at)
    WHERE started_by = 'schedule';
DROP INDEX fcon.run_scheduled_slice;

CREATE UNIQUE INDEX task_seal_open_per_kind_way
    ON fcon.task (tenant_id, partition_id, is_hosted, (trigger = 'comparison'))
    WHERE kind = 'seal' AND state IN ('queued', 'waiting');
DROP INDEX fcon.task_seal_open_per_kind;
