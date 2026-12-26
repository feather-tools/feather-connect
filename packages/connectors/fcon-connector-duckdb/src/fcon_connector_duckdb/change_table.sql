-- The record of changes of Feather Connect's connector for DuckDB and MotherDuck (ADR 0042).
--
-- Every block the write side writes records here, in the same transaction, each change and the
-- row as it was before, so a delivery can be reversed for 30 days; blocks older than that are
-- removed as writes go on. Create it once, in the database the connection writes to, as the
-- connection's change_table names it (main.fcon_change unless set: change the name below to match
-- when it is set).
CREATE TABLE main.fcon_change (
    -- the change's idempotency key; <block key>:removed:<row key> for a slice's removed row; the block key for the
    -- block itself, which says the block was written
    change_ref VARCHAR PRIMARY KEY,
    delivery_id VARCHAR NOT NULL,
    block_no INTEGER NOT NULL,
    change_no INTEGER NOT NULL,  -- the change's place in its block; 0 for a removed row and for the block
    target VARCHAR NOT NULL,  -- the table written, as the flow named it
    key_column VARCHAR NOT NULL,  -- the table's key column, as the flow named it
    row_key VARCHAR NOT NULL,  -- the row's key as text; empty for a block
    op VARCHAR NOT NULL CHECK (op IN ('written', 'added', 'changed', 'deleted', 'marked', 'appended', 'removed')),
    before MAP(VARCHAR, VARCHAR),  -- the row as it was, each column's value as text; null when the change added it
    after MAP(VARCHAR, VARCHAR),  -- the values an append added, so its reverse removes that one row
    written_at TIMESTAMPTZ NOT NULL,
    reversed_at TIMESTAMPTZ
);
