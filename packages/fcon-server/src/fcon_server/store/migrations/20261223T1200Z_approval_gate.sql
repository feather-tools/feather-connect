-- What the approval gate keeps (approval-gate, design decisions 2, 3 and 7; ADR 0048).
-- Expand-only: one new table; columns that are optional or have a default, which the previous
-- release ignores, with their foreign key and indexes; and two fixed sets widened.

-- Rows only added, then deleted, written in bulk and never audited (ADRs 0022 and 0048): the
-- changes of a delivery's block that wait for approval, each as it would be sent, with what the
-- destination had and why it waits, as one zstd Parquet file.
-- Not split by day, unlike the delivery answers: a hold never times out, and a block goes only
-- once each of its changes is rejected or replaced, or its delivery has ended for good. So any day
-- may hold a block still needed and could never be dropped whole; blocks are deleted one by one.
-- A block of a delivery may be kept twice, when what is left of it is judged again under a new policy.
CREATE TABLE fcon.kept_change_block (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    delivery_id uuid NOT NULL,
    block_number integer NOT NULL,
    row_count integer NOT NULL,
    data bytea NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT kept_change_block_of_delivery FOREIGN KEY (tenant_id, delivery_id)
        REFERENCES fcon.delivery (tenant_id, id)
);

CREATE INDEX kept_change_block_delivery ON fcon.kept_change_block (tenant_id, delivery_id, block_number);

-- A record waiting for approval, one row per change (a split record waits as several): the name of
-- the rule that holds it, the digest of its group's value, and the block and row that keep it. The
-- values that matched are in the block, never here, since these rows are audited. The row outlives
-- its block. All null for a record waiting for its parent, and for one held by an earlier release.
ALTER TABLE fcon.waiting_record
    ADD COLUMN rule text,
    ADD COLUMN group_digest text COLLATE pg_c_utf8,
    ADD COLUMN change_id text COLLATE pg_c_utf8,
    ADD COLUMN kept_block_id uuid,
    ADD COLUMN kept_row integer,
    ADD CONSTRAINT waiting_record_kept_block FOREIGN KEY (tenant_id, kept_block_id)
        REFERENCES fcon.kept_change_block (tenant_id, id) ON DELETE SET NULL (kept_block_id),
    ADD CONSTRAINT waiting_record_kept_row CHECK (kept_block_id IS NULL OR kept_row IS NOT NULL);

CREATE INDEX waiting_record_kept_block_id ON fcon.waiting_record (tenant_id, kept_block_id);
-- A resumed attempt never holds a change twice: ON CONFLICT DO NOTHING.
CREATE UNIQUE INDEX waiting_record_change_waits_once ON fcon.waiting_record (tenant_id, delivery_id, change_id)
    WHERE state = 'waiting';

-- A later change of a record or a group that waits for approval waits behind it (decision 7): it
-- waits for `earlier`, with the digest of the group it is behind, if it is one, and points to its
-- record in its version, since it is shaped and judged only once the one in front is decided.
-- A record sent again may have to wait again: `origin_delivery_id` is then the delivery it first came
-- in, whose slice it is read from when it has no version. The delivery that took it out is
-- `delivery_id`, as for every waiting record.
ALTER TABLE fcon.waiting_record
    ADD COLUMN origin_delivery_id uuid,
    ADD CONSTRAINT waiting_record_of_origin FOREIGN KEY (tenant_id, origin_delivery_id)
        REFERENCES fcon.delivery (tenant_id, id),
    DROP CONSTRAINT waiting_record_waits_for,
    ADD CONSTRAINT waiting_record_waits_for CHECK (waits_for IN ('approval', 'parent', 'earlier')),
    DROP CONSTRAINT waiting_record_waits_for_what,
    ADD CONSTRAINT waiting_record_waits_for_what CHECK (
        CASE waits_for
            WHEN 'approval' THEN hold_id IS NOT NULL
            WHEN 'parent' THEN parent_key IS NOT NULL AND parent_route_id IS NOT NULL
            ELSE true
        END
    );

CREATE INDEX waiting_record_origin ON fcon.waiting_record (tenant_id, origin_delivery_id);

-- What judging the whole delivery decided, before its first write, with the fingerprint of the
-- policy it was judged under, so a resumed attempt judges it again only when that changed; and how
-- many of its changes each rule matched, by the rule's name, held or only watched. Audited with the
-- row, so never a record's key or value.
-- A released delivery of kept changes has the content `kept`: it sends them as they were kept.
-- `waiting_for_earlier` counts the records taken out of it to wait behind an earlier change.
ALTER TABLE fcon.delivery
    ADD COLUMN waiting_for_earlier bigint NOT NULL DEFAULT 0,
    ADD COLUMN verdict jsonb,
    ADD COLUMN verdict_policy text,
    ADD COLUMN matched_by_rule jsonb NOT NULL DEFAULT '{}',
    ADD CONSTRAINT delivery_verdict_policy CHECK ((verdict IS NULL) = (verdict_policy IS NULL)),
    DROP CONSTRAINT delivery_content,
    ADD CONSTRAINT delivery_content CHECK (content IN ('changes', 'state', 'records', 'kept'));

-- An attempt that kept a whole delivery to wait for approval, having sent nothing, ends held.
ALTER TABLE fcon.delivery_attempt
    DROP CONSTRAINT delivery_attempt_state,
    ADD CONSTRAINT delivery_attempt_state
        CHECK (state IN ('running', 'succeeded', 'retried', 'failed', 'crashed', 'held'));
