-- Switching a package between installed versions (package-switch, design decisions 1 and 3).
-- Expand-only: one new table and one optional column, which the previous release ignores.

-- When a switch to the version first took effect: the version has served here, so a switch may
-- go back to it (R2.21). Null for a version never switched on.
ALTER TABLE fcon.published_version ADD COLUMN first_served_at timestamptz;

-- Rows change: one per package of the tenant, made at its first switch. The switched-on version
-- (null until a first switch takes effect), and a switch in progress: its target, when it was
-- asked for, the starts that failed (from any worker), the last start's error, and whether it is
-- switching or failed after ten failed starts. Every write is at the row version read (#64 round 1).
CREATE TABLE fcon.package_state (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package_id uuid NOT NULL,
    live_version_id uuid,
    target_version_id uuid,
    state text NOT NULL CONSTRAINT package_state_state CHECK (state IN ('none', 'switching', 'failed')),
    started_at timestamptz,
    failed_starts integer NOT NULL DEFAULT 0 CONSTRAINT package_state_failed_starts_rule CHECK (failed_starts >= 0),
    last_error text CONSTRAINT package_state_last_error_rule CHECK (char_length(last_error) <= 1000),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT package_state_unique UNIQUE (tenant_id, package_id),
    CONSTRAINT package_state_of_package FOREIGN KEY (tenant_id, package_id) REFERENCES fcon.package (tenant_id, id),
    CONSTRAINT package_state_live FOREIGN KEY (tenant_id, live_version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT package_state_target FOREIGN KEY (tenant_id, target_version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT package_state_switch CHECK (
        (state = 'none') = (target_version_id IS NULL) AND (state = 'none') = (started_at IS NULL)
    )
);

CREATE INDEX package_state_live ON fcon.package_state (tenant_id, live_version_id);
CREATE INDEX package_state_target ON fcon.package_state (tenant_id, target_version_id);
