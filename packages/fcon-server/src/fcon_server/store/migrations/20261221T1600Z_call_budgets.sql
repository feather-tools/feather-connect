-- Call budgets (call-budgets, design decisions 2, 3 and 8; ADR 0048).
-- Expand-only: two new tables, and one optional column, which the previous
-- release ignores. The rules on names and numbers live in
-- fcon_server.budgets; the checks here only keep a bug from storing what
-- those rules refuse.

-- Rows change: an operator's limits of one budget, a name the code gives on a
-- dataset or a route. Each limit is optional (null: no limit over that
-- window); the reserved share is the whole percent of each limit kept for
-- high-priority work. Written through the store's helpers, so each change is
-- audited with its reason. Cleared to nulls, never deleted.
CREATE TABLE fcon.budget (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT budget_name_rule CHECK (name ~ '^[a-z][a-z0-9-]{0,63}$'),
    per_second integer CONSTRAINT budget_per_second CHECK (per_second > 0),
    per_minute integer CONSTRAINT budget_per_minute CHECK (per_minute > 0),
    per_hour integer CONSTRAINT budget_per_hour CHECK (per_hour > 0),
    per_day integer CONSTRAINT budget_per_day CHECK (per_day > 0),
    reserved_percent integer NOT NULL DEFAULT 0
        CONSTRAINT budget_reserved_percent CHECK (reserved_percent BETWEEN 0 AND 90),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT budget_name_unique UNIQUE (tenant_id, name)
);

-- Rows change: the calls one budget has used in its current window of one
-- length, its start by the database's clock, aligned to the epoch (ADR 0029).
-- A row whose start is behind the current one is reset by the next take.
-- Written by fcon_server.budgets alone, stamped, without an audit record
-- (ADR 0048); locked in the order tenant, budget, length. A budget needs no
-- row of fcon.budget to be counted: its day window always is.
CREATE TABLE fcon.budget_window (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    budget text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT budget_window_budget_rule CHECK (budget ~ '^[a-z][a-z0-9-]{0,63}$'),
    length text NOT NULL CONSTRAINT budget_window_length CHECK (length IN ('second', 'minute', 'hour', 'day')),
    window_start timestamptz NOT NULL,
    used integer NOT NULL DEFAULT 0 CONSTRAINT budget_window_used CHECK (used >= 0),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT budget_window_unique UNIQUE (tenant_id, budget, length)
);

-- The budget a task waiting for one waits for (design decision 8): set when
-- the budget service parks it, cleared when it is woken, cancelled or waits
-- for anything else. With the task's "not before", the end of the window that
-- was full. Kept in step with the waiting reason by the code, not by a check:
-- the previous release wakes and parks tasks knowing nothing of it.
ALTER TABLE fcon.task ADD COLUMN waits_for_budget text COLLATE pg_c_utf8;

-- The task's waits for its budget in a row with no progress before them
-- (convention 19): set to 0 by a park after progress, else counted up once a
-- window: a park until the same end as the last one is the same wait, woken
-- early by calls given back. A task that would wait once more without
-- progress is failed lasting instead.
ALTER TABLE fcon.task ADD COLUMN budget_waits_without_progress integer NOT NULL DEFAULT 0;
ALTER TABLE fcon.task ADD COLUMN budget_waited_until timestamptz;
-- The keys of the cursors a read's parked claims were at (R5-1): a claim back at
-- one made no progress, so a cursor alternating across claims reaches the bound.
ALTER TABLE fcon.task ADD COLUMN budget_cursors_seen text[] NOT NULL DEFAULT '{}';

-- A budget's waiters, woken together; the leader's tick reads the due ones.
CREATE INDEX task_waiting_for_budget ON fcon.task (tenant_id, waits_for_budget)
    WHERE state = 'waiting' AND waiting_reason = 'budget';
