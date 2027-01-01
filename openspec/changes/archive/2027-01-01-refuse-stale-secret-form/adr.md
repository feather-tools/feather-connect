# ADR Review Manifest

- Status: completed
- Review date: 2027-01-01

## Review Summary

No new decision that outlives this change: it reuses the address fingerprint and the side's lock the
product already has.

## In-Force ADRs Reviewed

- 0036 (connection secrets sealed with Fernet): followed; the secret is sealed as before.
- 0044 (OAuth2 tokens shared and fetched by the worker): followed; the fingerprint and the side's lock are its own.
- 0057 (operators choose the sign-in): its form, saved whole, is not changed.

## New Durable ADRs Created

- None.
