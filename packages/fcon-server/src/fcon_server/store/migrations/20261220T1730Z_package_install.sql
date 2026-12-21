-- Installing, withdrawing and uninstalling package versions (package-install,
-- design decisions 2, 3 and 7). Expand-only: one new table and one optional
-- column, which the previous release ignores.

-- When the version was installed; null when it is not (never installed, or
-- uninstalled). A withdrawn version can still be installed (#64 point 7), so
-- the state alone does not say it.
ALTER TABLE fcon.published_version ADD COLUMN installed_at timestamptz;

-- Rows change: one install of a version asked for by an operator. Queued,
-- claimed by any worker (its token and a lease by the database's clock, ADR
-- 0029; a lease that ran out is claimed again, each claim counted in tries),
-- answered by the worker (the load check's output, at most 1 MB, or the
-- refusal of its own check), then done once the server has checked the answer
-- and recorded the outcome on the version. The worker's claim and the
-- sweeper's scan of answered requests read across tenants (ADR 0030).
CREATE TABLE fcon.install_request (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    version_id uuid NOT NULL,
    state text NOT NULL CONSTRAINT install_request_state CHECK (state IN ('queued', 'claimed', 'answered', 'done')),
    tries integer NOT NULL DEFAULT 0 CONSTRAINT install_request_tries_rule CHECK (tries >= 0),
    claim_token uuid,
    lease_ends_at timestamptz,
    answer bytea CONSTRAINT install_request_answer_rule CHECK (octet_length(answer) <= 1000000),
    refused_check text CONSTRAINT install_request_refused_check CHECK (refused_check IN ('load', 'environment')),
    refused_problem text,
    refused_fix text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT install_request_of_version FOREIGN KEY (tenant_id, version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT install_request_claim CHECK ((state = 'claimed') = (claim_token IS NOT NULL AND lease_ends_at IS NOT NULL)),
    CONSTRAINT install_request_refusal CHECK (
        (refused_check IS NULL) = (refused_problem IS NULL) AND (refused_check IS NULL) = (refused_fix IS NULL)
    ),
    CONSTRAINT install_request_answered CHECK (
        state <> 'answered' OR (answer IS NULL) <> (refused_check IS NULL)
    )
);

-- At most one open install per version: a second install finds it (written
-- ON CONFLICT DO NOTHING). Small, as only open requests are in it, so the
-- worker's claim and the sweeper's scan read it too.
CREATE UNIQUE INDEX install_request_open ON fcon.install_request (tenant_id, version_id)
    WHERE state <> 'done';
-- Every request of a version, done ones too, for the latest's outcome.
CREATE INDEX install_request_version ON fcon.install_request (tenant_id, version_id, created_at);
