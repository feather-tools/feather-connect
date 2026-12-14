-- A run of one slice (slice-table, design decision 3).
--
-- A run the scheduler starts for one row of a flow's table of slices names
-- the slice by its values, such as {"store": "store-01"}; a run with none
-- (by hand, or a flow without a table) plans every slice. The scheduled-run
-- key takes the slice, so two stores scheduled at one minute each get a run.
--
-- The old key is dropped here, a removal convention 15 defers: it is safe
-- now because it removes no data and loosens nothing the previous release
-- relies on. That release's starts have no slice, so the new key keeps them
-- unique per flow and time, and its ON CONFLICT DO NOTHING names no index.
ALTER TABLE fcon.run ADD COLUMN slice jsonb;

CREATE UNIQUE INDEX run_scheduled_slice ON fcon.run (tenant_id, flow_id, (coalesce(slice, '{}'::jsonb)), scheduled_at)
    WHERE started_by = 'schedule';
DROP INDEX fcon.run_scheduled;
