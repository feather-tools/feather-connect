# 0043. Webhooks are verified on the server with their connection's secret, by HMAC-SHA256 over the exact body

- Status: accepted (the owner, 20-Dec-2026)
- Date: 2026-12-20
- Decision-makers: the project owner
- Decided in: issue #58 (issue #49 points 2 and 8, rounds 3 and 4)

## Context and Problem Statement

A source's system sends its events to the hub. Only that system may feed the dataset, the check
must happen before anything is stored, within the 200 ms answer (Q-18), and the secret must be
kept like every other secret: sealed at rest, set by an operator, never shown (ADR 0036).

## Considered Options

- The server checks an HMAC-SHA256 of the exact body, in a header, with a secret of the dataset's
  source's connection, opened by the server itself; one answer for every refusal.
- The same check under the API's token, at `/api/v1/`.
- A timestamped signature with a replay window as the only scheme.
- Webhook secrets in a table of their own.

## Decision Outcome

Chosen option: the first. The address is `/hooks/<dataset>`, opened by the gate to the receiver's
own check. The scheme is named in code (`Events(secret=Secret(...), signature="hmac-sha256")`), and
a table of schemes takes more later. The secret is one of the source's connection's secrets; the
server opens it with `FCON_ENCRYPTION_KEY` for this check only, and it never reaches a host.
Replays are made harmless by the inbox taking an event id once and keeping a record's newest event.

### Consequences

- Good, because a webhook's secret is set, sealed, audited and listed where every secret is.
- Good, because a sender that signs its body, the common form, works as it is.
- Bad, because the server process opens a secret, which until now only workers did.
- Bad, because a captured request can be sent again; it changes nothing, but it is not refused.
- Rejected: the API's token (senders hold a signing secret, not our token); a timestamp window only
  (excludes body-only senders, and replays are harmless already); a table of their own (a second
  place for secrets).
