-- A connection's values (connection-secrets, design decision 8). Expand-only:
-- three new tables, which the previous release ignores. A connection is a name
-- the code gives (a connector's `connection`), not a row: values of a name the
-- code no longer uses are kept. The rules on names and values live in
-- fcon_server.connections; the checks here only keep a bug from storing what
-- those rules refuse.

-- Rows change: an operator's value of one setting of one connection, as text;
-- null once cleared, never deleted, as fcon.operator_setting.
CREATE TABLE fcon.connection_setting (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connection_setting_connection_rule CHECK (connection ~ '^[a-z][a-z0-9-]{0,63}$'),
    setting text COLLATE pg_c_utf8 NOT NULL,
    value text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_setting_unique UNIQUE (tenant_id, connection, setting)
);

-- Rows change: one secret of one connection, sealed with AES-256-GCM under
-- FCON_ENCRYPTION_KEY (ADR 0036): the nonce, then the ciphertext and its tag.
-- key_id tells which key sealed it. Never removed (design non-goals).
CREATE TABLE fcon.connection_secret (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT connection_secret_connection_rule CHECK (connection ~ '^[a-z][a-z0-9-]{0,63}$'),
    secret text COLLATE pg_c_utf8 NOT NULL,
    sealed bytea NOT NULL,
    key_id text COLLATE pg_c_utf8 NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_secret_unique UNIQUE (tenant_id, connection, secret)
);

-- Rows only added: one test of one connection, OK or the reason it failed;
-- the last one by created_at is shown with the connection.
CREATE TABLE fcon.connection_test (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    connection text COLLATE pg_c_utf8 NOT NULL,
    is_ok boolean NOT NULL,
    reason text,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT connection_test_reason CHECK (is_ok = (reason IS NULL))
);

CREATE INDEX connection_test_connection ON fcon.connection_test (tenant_id, connection, created_at);
