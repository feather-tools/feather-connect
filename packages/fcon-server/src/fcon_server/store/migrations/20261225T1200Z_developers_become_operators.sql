-- The developer role is retired (#190, ADR 0051): every user and API token that has it becomes an
-- operator's, in every tenant, each with an audit record of its own. The rules on the two role
-- columns still allow 'developer': the version before this one may be running during the upgrade.
--
-- An audit record is as the store writes one (fcon_server.store.transaction): the row before and
-- after, without its hash. Its id is Postgres's uuidv7(), the kind new_id() makes.

WITH changed AS (
    UPDATE fcon.user
    SET role = 'operator',
        updated_at = current_setting('fcon.now')::timestamptz,
        updated_by = 'system:migration',
        row_version = row_version + 1
    WHERE role = 'developer'
    RETURNING tenant_id, id, to_jsonb(OLD) - 'password_hash' AS before, to_jsonb(NEW) - 'password_hash' AS after
)
INSERT INTO fcon.audit
    (tenant_id, id, created_at, created_by, request_id, table_name, action, row_key, before, after, reason)
SELECT tenant_id, uuidv7(), current_setting('fcon.now')::timestamptz, 'system:migration', 'migration',
    'fcon.user', 'update', id::text, before, after, 'the developer role is retired (#190)'
FROM changed;

WITH changed AS (
    UPDATE fcon.api_token
    SET role = 'operator',
        updated_at = current_setting('fcon.now')::timestamptz,
        updated_by = 'system:migration',
        row_version = row_version + 1
    WHERE role = 'developer'
    RETURNING tenant_id, id, to_jsonb(OLD) - 'token_hash' AS before, to_jsonb(NEW) - 'token_hash' AS after
)
INSERT INTO fcon.audit
    (tenant_id, id, created_at, created_by, request_id, table_name, action, row_key, before, after, reason)
SELECT tenant_id, uuidv7(), current_setting('fcon.now')::timestamptz, 'system:migration', 'migration',
    'fcon.api_token', 'update', id::text, before, after, 'the developer role is retired (#190)'
FROM changed;
