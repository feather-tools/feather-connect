# ADR Review Manifest

- Status: completed
- Review date: 2026-12-20

## Review Summary

One choice of this change is hard to undo once senders are set up: how a webhook is verified and
where its secret lives. It is ADR 0043, **proposed**, for the owner to accept on issue 58. The rest
are in `design.md`.

## In-Force ADRs Reviewed

- 0036 (connection secrets sealed with Fernet): kept; the webhook secret is one of them.
- 0038 (the inbox): kept; the receiver stores through it.
- 0016 (one rights check) and 0032 (API tokens): not used by the receiver, whose signature is its check.

## New ADRs

- [0043](../../../adr/0043-webhooks-verified-on-the-server.md): webhooks verified on the server
  with their connection's secret, by HMAC-SHA256 over the exact body. Proposed.
