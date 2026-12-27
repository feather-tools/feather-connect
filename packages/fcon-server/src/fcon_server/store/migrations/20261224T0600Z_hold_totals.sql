-- How much a hold holds, counted without reading what is kept (approval-gate, decision 9; the owner,
-- 24-Dec-2026): an approver may approve every page of a hold unseen, so every page, the decision's
-- confirmation and its audit record give its totals. Only adds.

-- How many changes of each kind a kept block holds, as an approval would send them: new where the
-- destination lacks the record as far as known, deletes (one a slice's replacement leaves out
-- included), and updates otherwise. A delete the destination skips is none of them.
ALTER TABLE fcon.kept_change_block
    ADD COLUMN new_count integer NOT NULL DEFAULT 0,
    ADD COLUMN update_count integer NOT NULL DEFAULT 0,
    ADD COLUMN delete_count integer NOT NULL DEFAULT 0;

-- The kind of a change waiting for approval, as above; null for a record waiting for its parent or
-- for an earlier change, which waits for no approval.
ALTER TABLE fcon.waiting_record
    ADD COLUMN change_kind text,
    ADD CONSTRAINT waiting_record_change_kind CHECK (change_kind IN ('new', 'update', 'delete'));

-- What the hold's last decision decided, in all and of each kind, written with it, so its audit
-- record says how much was approved or rejected.
ALTER TABLE fcon.hold
    ADD COLUMN decided_totals jsonb;
