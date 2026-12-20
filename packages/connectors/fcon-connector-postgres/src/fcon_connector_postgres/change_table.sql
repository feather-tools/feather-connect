-- The record of changes of Feather Connect's connector for Postgres (ADR 0042).
--
-- Every block the write side writes records here, in the same transaction, each change and the
-- row as it was before, so a delivery can be reversed for 30 days; rows older than that are
-- removed as writes go on. Create it once, as a user that may create tables, as the connection's
-- change_table names it (public.fcon_change unless set: change the name below to match when it is
-- set). Then let the write side's user write it:
--
--     GRANT SELECT, INSERT, UPDATE, DELETE ON public.fcon_change TO <the write side's user>;
CREATE TABLE public.fcon_change (
    -- the change's idempotency key; <block key>:removed:<row key> for a slice's removed row; the block key for the
    -- block itself, which says the block was written
    change_ref text PRIMARY KEY,
    change_no bigint GENERATED ALWAYS AS IDENTITY,  -- the order the changes were written in, undone last first
    delivery_id text NOT NULL,
    block_no integer NOT NULL,
    target text NOT NULL,  -- the table written, as the flow named it
    row_key jsonb NOT NULL,  -- the row's key column and its value as text: {"order_id": "1002"}; {} for a block
    op text NOT NULL CHECK (op IN ('written', 'added', 'changed', 'deleted', 'marked', 'appended', 'removed')),
    before jsonb,  -- the row as it was; null when the change added it
    after jsonb,  -- the row an append added, so its reverse removes that one row
    written_at timestamptz NOT NULL,
    reversed_at timestamptz
);
CREATE INDEX fcon_change_delivery ON public.fcon_change (delivery_id, block_no);
CREATE INDEX fcon_change_written ON public.fcon_change (written_at);
