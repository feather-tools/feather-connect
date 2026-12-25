# 0051. Secrets sealed again under a new key: one audit record a run, and no new version

- Status: accepted (the owner, 25-Dec-2026)
- Date: 2026-12-25
- Decision-makers: the project owner
- Decided in: issue #129 (`openspec/changes/reseal-secrets`, design decisions 2 and 3)

## Context and Problem Statement

`fcon secrets reseal` (R10.14) seals every stored secret again under the current
`FCON_ENCRYPTION_KEY`. Conventions 12 and 14 say a changed row gets a new version, its time and
who changed it, and an audit record of its own, all from the store's helpers. Here no value
changes, only its encryption; and issue #129 asks for one audit record a run. The key belongs to
the install, so the rows are every tenant's, while convention 11 lets only the engine read across
tenants.

## Considered Options

- Plain SQL that writes the sealed bytes and the key id only, each row in its own transaction, and
  one audit record a run in each tenant.
- The store's `update` for each row.
- `update`'s stamps, without its audit record.

## Decision Outcome

Chosen option: "the sealed bytes and the key id only", because the row's version and its last
change describe its value, which people and the product read them for:

- the connection's page shows who set a secret and when;
- an operator's edit applies at the version read, and the value read has not changed;
- a side's OAuth2 token is bound to its secrets' versions, so new ones would make every side sign
  in again at the same moment, against systems that refuse too many sign-ins.

Only `fcon_server.resealing` writes this way. The rows to move are found by one named statement
across tenants, which gives tenant, table and id, never a sealed value; each row is then read and
written in its own tenant's context.

### Consequences

- Good, because changing the key is invisible to operators, forms and the systems signed in to.
- Good, because the audit log has one line a run, with its counts, not hundreds saying "changed".
- Bad, because conventions 11, 12 and 14 gain an exception, checked by review.
- Bad, because the log can't say which secrets a run moved; the row's key id says which key it is
  under now.

### Rejected options

- **The store's `update`**: an audit record per secret, and "set by" replaced by the command.
- **Stamps without the audit record**: the same loss, with less said about it.
