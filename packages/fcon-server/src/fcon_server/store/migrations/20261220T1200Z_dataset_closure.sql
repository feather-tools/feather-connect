-- A source closes a period (webhooks, design decision 7; R3.19).
-- Expand-only: one new table, and one optional column, which the previous
-- release ignores.

-- Rows change: the time each dataset's source said no more data before it
-- will come, one row per dataset, only ever moved forward, in the seal of a
-- read whose blocks said it. Readiness counts the dataset read through every
-- period that ends by then.
CREATE TABLE fcon.dataset_closure (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    dataset_id uuid NOT NULL,
    closed_through timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, dataset_id)
);

-- The latest time a read's blocks said the source closed through, kept on
-- each of its open versions until they seal. Null when none said one.
ALTER TABLE fcon.version ADD COLUMN closed_through timestamptz;
