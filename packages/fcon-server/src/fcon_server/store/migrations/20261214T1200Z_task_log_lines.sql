-- A task's log lines and the runs' paging index (basic-dashboard, design
-- decisions 1 and 2; ADR 0037). Expand-only: one new table and one new index,
-- which the previous release ignores.

-- Rows only added: one per line a task's package logged, already masked,
-- written set-based by the worker without an audit record (ADR 0037). run_id
-- is the task's run, none for a deliver task outside a run; attempt is the
-- number of the attempt that logged it. Ordered by logged_at, then id (UUIDv7).
CREATE TABLE fcon.task_log_line (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid,
    attempt integer NOT NULL CONSTRAINT task_log_line_attempt CHECK (attempt >= 0),
    logged_at timestamptz NOT NULL,
    level text NOT NULL CONSTRAINT task_log_line_level
        CHECK (level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')),
    logger text NOT NULL,
    message text NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT task_log_line_of_task FOREIGN KEY (tenant_id, task_id) REFERENCES fcon.task (tenant_id, id),
    CONSTRAINT task_log_line_of_run FOREIGN KEY (tenant_id, run_id) REFERENCES fcon.run (tenant_id, id)
);

-- A task's log and a run's whole log, each in the order written, paged by key.
CREATE INDEX task_log_line_task ON fcon.task_log_line (tenant_id, task_id, logged_at, id);
CREATE INDEX task_log_line_run ON fcon.task_log_line (tenant_id, run_id, logged_at, id);

-- The runs, newest first, paged by key.
CREATE INDEX run_created_at ON fcon.run (tenant_id, created_at, id);
