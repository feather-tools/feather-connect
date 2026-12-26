-- The newest version wins (newest-version-wins, design decisions 1 and 5, § Migration Plan; ADRs 0053
-- and 0054). Only adds, but for two unique indexes replaced by wider ones, as 20261213T1300Z did: the
-- previous release's server goes on beside this one; its workers are stopped for the upgrade.

-- Tickets: numbers that only go up, for every machine, whatever any clock does. A read draws one
-- before each question to its source (asked), and one in the transaction that stores each block
-- (answered). The upgrade grants the app user the sequence.
CREATE SEQUENCE fcon.read_ticket AS bigint;

-- Each block keeps the tickets of its question and its answer; each record those of the block that
-- last settled it. A row of the previous release has none: anything is newer than it.
ALTER TABLE fcon.record_block ADD COLUMN asked bigint, ADD COLUMN answered bigint;
ALTER TABLE fcon.record_state ADD COLUMN asked bigint, ADD COLUMN answered bigint;

-- The way a version reads its slice: a batch read, a comparison, or a fetch by key. A slice has one
-- open version of each way. A version of the previous release is a read. Once its list has ended, a
-- complete read keeps the list's asked ticket, for the checks of what the list lacked.
ALTER TABLE fcon.version
    ADD COLUMN way text NOT NULL DEFAULT 'read'
        CONSTRAINT version_way CHECK (way IN ('read', 'comparison', 'fetch')),
    ADD COLUMN list_asked bigint;

-- A ticket of the dataset's seals (design § Migration Plan): optional, none before the upgrade.
ALTER TABLE fcon.dataset_progress ADD COLUMN sealed_ticket bigint;

-- One open read per slice and way, in place of one per slice. The previous release's reads are all
-- of the way read, so they still exclude each other.
CREATE UNIQUE INDEX version_one_open_per_way ON fcon.version (tenant_id, partition_id, way) WHERE state = 'open';
DROP INDEX fcon.version_one_open;

-- One open seal task of each kind per slice, a run's and an event seal's (is_hosted), in place of one
-- per slice. The previous release adds seal tasks with ON CONFLICT DO NOTHING, naming no index.
CREATE UNIQUE INDEX task_seal_open_per_kind ON fcon.task (tenant_id, partition_id, is_hosted)
    WHERE kind = 'seal' AND state IN ('queued', 'waiting');
DROP INDEX fcon.task_seal_open;
