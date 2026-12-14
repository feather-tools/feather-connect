# 0036. Connection secrets are sealed with Fernet under FCON_ENCRYPTION_KEY, with the cryptography library

- Status: accepted (owner, 14-Dec-2026)
- Date: 2026-12-14
- Decision-makers: the project owner
- Decided in: issue #105 (`openspec/changes/connection-secrets`, design Decision 3)

## Context and Problem Statement

Operators now set a connection's secrets (API keys, client secrets) on the server, and workers
hand them to package hosts (#105). R10.3 says secrets stored in the database are encrypted with a
key kept outside it. The standard library has no authenticated encryption, and the server's only
key today, `FCON_SECRET_KEY`, signs sessions and sign-in tokens; the worker deliberately holds no
key (`deploy/compose.yaml`).

## Considered Options

- Fernet from the `cryptography` library, under a new `FCON_ENCRYPTION_KEY`.
- AES-256-GCM from the same library, under the same new key.
- The key derived from `FCON_SECRET_KEY` instead of a new one.
- Postgres `pgcrypto` (`pgp_sym_encrypt`), the key sent with each query.
- No stored secrets: each one an environment variable of the worker.
- An external secret manager (a cloud provider's vault, HashiCorp Vault), the database keeping
  only a reference.

## Decision Outcome

Chosen option: "Fernet with `cryptography`, under `FCON_ENCRYPTION_KEY`". `FCON_ENCRYPTION_KEY`
is a Fernet key: 32 random bytes in URL-safe base64. Fernet is AES-128-CBC with HMAC-SHA256, a
fresh IV per token, behind one call to seal and one to open, so the project writes no
cryptographic code of its own. Each secret is sealed as one token of its tenant, connection, name
and value; opening checks the names against the row, so a value copied to another row does not
open. The row keeps a key id, so a value sealed under another key is reported as such.

An optional `FCON_ENCRYPTION_KEY_PREVIOUS` still opens what it sealed (`MultiFernet`), so the
key is replaced the way `FCON_SECRET_KEY` is: the new key seals, the old one only opens, and
each secret set again moves to the new key. A key that is not a Fernet key is a settings problem
whose message shows a command that makes one.

`cryptography` is the Python Cryptographic Authority's library: maintained, widely deployed,
with wheels for every platform the project builds on.

### Consequences

- Good, because a database copy or backup holds no secret readable without the key.
- Good, because the worker gets a key that opens secrets and signs nothing, and replacing
  `FCON_SECRET_KEY` (sessions) leaves the stored secrets readable.
- Good, because the key can be replaced without losing secrets, by giving the old one as
  `FCON_ENCRYPTION_KEY_PREVIOUS`.
- Bad, because there is one more variable to keep safe and deploy; losing it loses every stored
  secret, which operators then set again.
- Bad, because retiring an old key means every secret it sealed is set again; a command that
  seals them all again under the new key is R10.14 (M1.1).
- Neutral: Fernet has no associated data, so the place is sealed inside the token and checked on
  opening; a token is about a third longer than AES-GCM's bytes, which a few secrets per
  connection do not notice.

### Rejected options

- **AES-256-GCM.** Just as sound, but the project would choose the key derivation, the nonce
  and its layout, and the associated data itself: more of its own cryptographic code to get
  right and review, for nothing an operator sees.
- **`pgcrypto`.** Sends the key into the database with each query, where statement logs and
  `pg_stat_statements` can keep it; the key would no longer be outside the database.
- **Environment variables only.** An operator could not set or test a secret from the server or
  a page (#87), and every secret change would mean redeploying the worker.
- **An external secret manager.** Ties the product to a provider or another service to run and
  reach, too much for a one-machine install; it can come later behind the same service.
- **Deriving the key from `FCON_SECRET_KEY`.** Hands the worker the key that signs sessions, and
  ties the two replacements together: replacing the session key would make every stored secret
  unreadable.
