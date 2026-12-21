-- Two more failures of a side's sign-in, both found by the token service before any call
-- (oauth2-tokens, design decision 5; issue 88, C1): a sign-in setting or secret not set
-- (not_set), and a sign-in secret saved under other token or base addresses (other_address).
-- Expand-only: the check only widens, so the previous release, which writes neither, still runs.
ALTER TABLE fcon.connection_token DROP CONSTRAINT connection_token_failure;
ALTER TABLE fcon.connection_token ADD CONSTRAINT connection_token_failure CHECK (failure IN (
    'invalid_grant', 'invalid_client', 'invalid_scope', 'unauthorized_client', 'unsupported_grant_type',
    'invalid_request', 'refused', 'rejected', 'short_lived', 'address', 'not_set', 'other_address'
));
