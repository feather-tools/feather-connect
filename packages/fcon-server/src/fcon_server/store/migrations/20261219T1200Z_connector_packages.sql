-- Connector packages (connector-packages, design decisions 5 and 6; ADR 0041).
-- Expand-only: one new table, and one optional column, which the previous
-- release ignores.

-- Rows only added: a connector package that a package version's code binds,
-- as its definitions file lists it (`connector_packages`): its distribution's
-- name and installed version, and the whole item (display name, capabilities,
-- streams, operations) as `description`. Written with the package version's
-- recording, in its transaction; a package version lists a package once.
CREATE TABLE fcon.connector_package_use (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package_version_id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connector_package_use_name_rule CHECK (name ~ '^[a-z][a-z0-9-]{0,63}$'),
    version text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connector_package_use_version_rule CHECK (char_length(version) BETWEEN 1 AND 64),
    description jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connector_package_use_once UNIQUE (tenant_id, package_version_id, name),
    CONSTRAINT connector_package_use_of_version FOREIGN KEY (tenant_id, package_version_id)
        REFERENCES fcon.package_version (tenant_id, id)
);

-- A connection's test of a connector package's connection: the self-check's
-- lines (a side, a stream, an operation or a warning, each with its outcome
-- and its reason, masked), as a JSON array. Null for a test that has none.
ALTER TABLE fcon.connection_test ADD COLUMN lines jsonb;
