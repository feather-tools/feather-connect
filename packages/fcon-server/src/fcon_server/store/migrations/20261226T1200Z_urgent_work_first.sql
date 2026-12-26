-- What runs first in a flow (urgent-work-first; ADR 0056). Only adds: the previous release claims
-- oldest first and ignores all of it.

-- What started the task's work: an operator by hand, an event, the scheduled poll or the full
-- comparison. The claim takes a flow's tasks in that order. A task of the previous release is a poll.
ALTER TABLE fcon.task
    ADD COLUMN trigger text NOT NULL DEFAULT 'poll'
        CONSTRAINT task_trigger CHECK (trigger IN ('manual', 'event', 'poll', 'comparison'));

-- When the task was last claimed, by the database's clock: a trigger none of whose tasks was claimed
-- for a minute gets its turn, ahead of the order.
ALTER TABLE fcon.task ADD COLUMN last_claimed_at timestamptz;
CREATE INDEX task_last_claimed ON fcon.task (tenant_id, flow_id, trigger, last_claimed_at)
    WHERE last_claimed_at IS NOT NULL;

-- Of the window's used calls, those of urgent work (started by hand or by an event), so neither urgent
-- nor scheduled work takes the share kept for the other.
ALTER TABLE fcon.budget_window
    ADD COLUMN used_urgent integer NOT NULL DEFAULT 0
        CONSTRAINT budget_window_used_urgent CHECK (used_urgent >= 0);
