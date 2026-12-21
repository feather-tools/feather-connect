-- The grant a side's new refresh token, the one the system gave, was given under (oauth2-tokens,
-- design decision 4; issue 88, A4): a package version that signs the side in by another grant
-- drops it, so the operator's refresh token is signed in with again. Expand-only: an optional
-- column, which the previous release ignores.
ALTER TABLE fcon.connection_token ADD COLUMN refresh_grant text COLLATE pg_c_utf8
    CONSTRAINT connection_token_refresh_grant CHECK (refresh_grant IN ('refresh_token', 'client_credentials'));
