# ADR Review Manifest

- Status: completed
- Review date: 2027-01-01

## Review Summary

One new decision, ADR 0068: one starting schema, once, and nothing kept for versions never released. It amends
ADR 0052 and ADR 0059. The owner accepted it on 01-Jan-2027.

## In-Force ADRs Reviewed

- 0023 (record blocks by day): the tables stay as they are; the unused `location` column goes.
- 0027, 0030, 0035 (the engine, its work across tenants, the scheduler's row): unchanged.
- 0052 (three roles, no developer): amended by 0068.
- 0059 (approval rules written with symbols): amended by 0068.
- 0064 (changes go through the server): `fcon db upgrade` stays one of its exceptions.
