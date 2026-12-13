# 0036. Connection secrets are sealed with AES-GCM under FCON_ENCRYPTION_KEY, with the cryptography library

- Status: proposed
- Date: 2026-12-13
- Decision-makers: the project owner
- Decided in: issue #105 (`openspec/changes/connection-secrets`, design Decision 3)

## Context and Problem Statement

Operators now set a connection's secrets (API keys, client secrets) on the server, and workers
hand them to package hosts (#105). R10.3 says secrets stored in the database are encrypted with a
key kept outside it. The standard library has no authenticated encryption, and the server's only
key today, `FCON_SECRET_KEY`, signs sessions and sign-in tokens; the worker deliberately holds no
key (`deploy/compose.yaml`).

## Considered Options

- AES-256-GCM with the `cryptography` library, under a new `FCON_ENCRYPTION_KEY`.
- The same, with the key derived from `FCON_SECRET_KEY`.
- Postgres `pgcrypto` (`pgp_sym_encrypt`), the key sent with each query.
- No stored secrets: each one an environment variable of the worker.

## Decision Outcome

Chosen option: "AES-256-GCM with `cryptography`, under `FCON_ENCRYPTION_KEY`". HKDF-SHA256 turns
the key (at least 32 characters) into the AES key; each value gets a fresh nonce and is bound to
its tenant, connection and name as associated data; the row keeps a key id, so a value sealed
under another key is reported as such. `cryptography` is the Python Cryptographic Authority's
library: real, maintained, widely deployed, with wheels for every platform the project builds on.

### Consequences

- Good, because a database copy or backup holds no secret readable without the key.
- Good, because the worker gets a key that opens secrets and signs nothing, and rotating
  `FCON_SECRET_KEY` (sessions) leaves the stored secrets readable.
- Bad, because there is one more variable to keep safe and deploy; losing it loses every stored
  secret, which operators then set again.
- Bad, because changing the key needs re-sealing, which is R10.14 (M1.1); until then a new key
  means setting the secrets again.
- Rejected: deriving from `FCON_SECRET_KEY`, which hands the worker the session-signing key and
  ties the two rotations together; `pgcrypto`, which sends the key into the database, where
  statement logs can keep it; environment variables only, which an operator cannot set from the
  server or a page (#87).
