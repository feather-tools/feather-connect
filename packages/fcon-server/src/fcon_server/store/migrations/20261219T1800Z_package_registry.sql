-- The package registry (package-registry, design decisions 3 to 8; ADR 0045).
-- Expand-only: eight new tables and one column with a default, which the
-- previous release ignores. The rules on names, versions, sizes and states
-- live in fcon_server.registry; the checks here only keep a bug from storing
-- what those rules refuse. Every file is kept once per tenant (#64 round 1:
-- nothing is shared across tenants).

-- Rows change: one file of the registry, a package file or a library's wheel,
-- keyed by its SHA-256. Incomplete while its chunks are written, then complete
-- with its size; the sweeper removes one left incomplete for a day.
CREATE TABLE fcon.stored_file (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    sha256 text COLLATE pg_c_utf8 NOT NULL CONSTRAINT stored_file_sha256_rule CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size bigint NOT NULL CONSTRAINT stored_file_size_rule CHECK (size >= 0),
    is_complete boolean NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, sha256)
);

-- The sweeper's scan of files left incomplete reads only those.
CREATE INDEX stored_file_incomplete ON fcon.stored_file (tenant_id, updated_at) WHERE NOT is_complete;

-- Rows only added: a stored file's bytes, in chunks of at most 1 MB numbered
-- from 0. Written set-based through plain SQL, never audited, so the audit log
-- never holds a file's contents (ADR 0045). Removed with their file.
CREATE TABLE fcon.stored_file_chunk (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    sha256 text COLLATE pg_c_utf8 NOT NULL,
    number integer NOT NULL CONSTRAINT stored_file_chunk_number_rule CHECK (number >= 0),
    data bytea NOT NULL CONSTRAINT stored_file_chunk_data_rule CHECK (octet_length(data) BETWEEN 1 AND 1048576),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, sha256, number),
    CONSTRAINT stored_file_chunk_of_file FOREIGN KEY (tenant_id, sha256)
        REFERENCES fcon.stored_file (tenant_id, sha256)
);

-- A wheel or a package file is compressed already: Postgres keeps the chunks
-- out of line without trying to compress them again.
ALTER TABLE fcon.stored_file_chunk ALTER COLUMN data SET STORAGE EXTERNAL;

-- Rows only added: a package of the registry, by its name.
CREATE TABLE fcon.package (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT package_name_rule CHECK (name ~ '^[a-z][a-z0-9-]{0,63}$'),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT package_name_unique UNIQUE (tenant_id, name)
);

-- Rows change: one published version of a package, with the checksum of its
-- file. All six states from the start, so later builds (#67, #68) add no value
-- to the check (#64 round 2). A version number, once published, stays taken.
-- Its summary and contract come from the file's manifest, so an incomplete
-- version has none yet. The rate of publishes counts a creator's rows of the
-- last hour.
CREATE TABLE fcon.published_version (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    package_id uuid NOT NULL,
    version text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT published_version_version_rule CHECK (char_length(version) BETWEEN 1 AND 64),
    checksum text COLLATE pg_c_utf8 NOT NULL,
    summary text,
    contract integer,
    state text NOT NULL CONSTRAINT published_version_state CHECK (
        state IN ('incomplete', 'published', 'installing', 'installed', 'refused', 'withdrawn')
    ),
    refused_because text,
    published_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT published_version_unique UNIQUE (tenant_id, package_id, version),
    CONSTRAINT published_version_of_package FOREIGN KEY (tenant_id, package_id)
        REFERENCES fcon.package (tenant_id, id),
    CONSTRAINT published_version_file FOREIGN KEY (tenant_id, checksum)
        REFERENCES fcon.stored_file (tenant_id, sha256),
    CONSTRAINT published_version_described CHECK (
        state = 'incomplete' OR (summary IS NOT NULL AND contract IS NOT NULL AND published_at IS NOT NULL)
    )
);

CREATE INDEX published_version_checksum ON fcon.published_version (tenant_id, checksum);
-- The sweeper's scan of versions left incomplete reads only those.
CREATE INDEX published_version_incomplete ON fcon.published_version (tenant_id, updated_at)
    WHERE state = 'incomplete';

-- Rows only added: a library's wheel kept in the registry, stored once per
-- tenant whichever version pins it, with the name and version the lock gives.
CREATE TABLE fcon.package_library (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    sha256 text COLLATE pg_c_utf8 NOT NULL,
    filename text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT package_library_filename_rule CHECK (char_length(filename) BETWEEN 1 AND 255),
    name text COLLATE pg_c_utf8 NOT NULL CONSTRAINT package_library_name_rule CHECK (char_length(name) BETWEEN 1 AND 255),
    version text COLLATE pg_c_utf8 NOT NULL
        CONSTRAINT package_library_version_rule CHECK (char_length(version) BETWEEN 1 AND 255),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, sha256),
    CONSTRAINT package_library_file FOREIGN KEY (tenant_id, sha256) REFERENCES fcon.stored_file (tenant_id, sha256)
);

-- Rows only added: a library wheel a published version's lock pins.
CREATE TABLE fcon.published_version_library (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    version_id uuid NOT NULL,
    library_sha256 text COLLATE pg_c_utf8 NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, version_id, library_sha256),
    CONSTRAINT published_version_library_of_version FOREIGN KEY (tenant_id, version_id)
        REFERENCES fcon.published_version (tenant_id, id),
    CONSTRAINT published_version_library_library FOREIGN KEY (tenant_id, library_sha256)
        REFERENCES fcon.package_library (tenant_id, sha256)
);

CREATE INDEX published_version_library_library ON fcon.published_version_library (tenant_id, library_sha256);

-- Rows change: a package index the tenant's libraries are fetched from, in
-- order of position. The password, if any, is sealed under
-- FCON_ENCRYPTION_KEY as a connection's secrets are (ADR 0036): the key id
-- tells which key sealed it. Never shown again. With no row, PyPI.
CREATE TABLE fcon.package_index (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    url text COLLATE pg_c_utf8 NOT NULL CONSTRAINT package_index_url_rule CHECK (char_length(url) BETWEEN 1 AND 2000),
    position integer NOT NULL,
    username text,
    password bytea,
    password_key_id text COLLATE pg_c_utf8,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT package_index_url_unique UNIQUE (tenant_id, url),
    CONSTRAINT package_index_password_key CHECK ((password IS NULL) = (password_key_id IS NULL))
);

-- Rows change: the tenant's registry limits, null meaning the default (a
-- 500 MB file, a 10 GB registry, 20 publishes an hour). Its row is also the
-- lock the quota is checked under.
CREATE TABLE fcon.registry_limit (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    file_bytes bigint CONSTRAINT registry_limit_file_rule CHECK (file_bytes > 0),
    quota_bytes bigint CONSTRAINT registry_limit_quota_rule CHECK (quota_bytes > 0),
    publishes_per_hour integer CONSTRAINT registry_limit_rate_rule CHECK (publishes_per_hour > 0),
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL,
    row_version bigint NOT NULL,
    PRIMARY KEY (tenant_id)
);

-- Each publish that passed the rate check, refused or not, so the rate counts attempts
-- (review round 1): a cut-off or refused upload still took the server's time and disk.
CREATE TABLE fcon.publish_attempt (
    tenant_id text COLLATE pg_c_utf8 NOT NULL REFERENCES fcon.tenant (tenant_id),
    id uuid NOT NULL,
    created_at timestamptz NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (tenant_id, id)
);

CREATE INDEX publish_attempt_creator ON fcon.publish_attempt (tenant_id, created_by, created_at);

-- A token may do all its role allows, or only publish (design decision 7).
-- Every token made before may do all.
ALTER TABLE fcon.api_token
    ADD COLUMN scope text NOT NULL DEFAULT 'all' CONSTRAINT api_token_scope CHECK (scope IN ('all', 'publish'));
