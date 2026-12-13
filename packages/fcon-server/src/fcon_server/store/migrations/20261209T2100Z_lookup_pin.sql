-- Lookup pins (route-transforms, design decision 4). Expand-only: one new
-- table, which the previous release ignores.
--
-- The first lookup of a dataset by a delivery or by a read fixes the
-- dataset's last commit number: one row per (owner, dataset), written with
-- ON CONFLICT DO NOTHING and read back, so retries and racing attempts get
-- the same number. The owner is a delivery, or a read, whose versions carry
-- its id (`version.read_id`). The snapshot pin keeps that state readable; it
-- is let go, and its column emptied, when the delivery ends (applied,
-- skipped, superseded, reversed or lost) or the read is sealed. The row is
-- kept: it says what the delivery or the version looked up.
CREATE TABLE fcon.lookup_pin (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    delivery_id uuid,
    read_id uuid,
    dataset_id uuid NOT NULL,
    commit_number bigint NOT NULL,
    snapshot_pin_id uuid,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT lookup_pin_one_owner CHECK (num_nonnulls(delivery_id, read_id) = 1),
    CONSTRAINT lookup_pin_of_delivery FOREIGN KEY (tenant_id, delivery_id) REFERENCES fcon.delivery (tenant_id, id),
    CONSTRAINT lookup_pin_of_dataset FOREIGN KEY (tenant_id, dataset_id) REFERENCES fcon.catalog_entry (tenant_id, id),
    CONSTRAINT lookup_pin_snapshot_pin FOREIGN KEY (tenant_id, snapshot_pin_id)
        REFERENCES fcon.snapshot_pin (tenant_id, id),
    CONSTRAINT lookup_pin_one_per_delivery UNIQUE (tenant_id, delivery_id, dataset_id),
    CONSTRAINT lookup_pin_one_per_read UNIQUE (tenant_id, read_id, dataset_id)
);

CREATE INDEX lookup_pin_dataset ON fcon.lookup_pin (tenant_id, dataset_id);
CREATE INDEX lookup_pin_snapshot_pin ON fcon.lookup_pin (tenant_id, snapshot_pin_id);
