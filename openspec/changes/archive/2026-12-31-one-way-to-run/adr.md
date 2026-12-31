# ADR Review Manifest

- Status: completed
- Review date: 2026-12-31

## Review Summary

One new decision, ADR 0065: a flow runs only through a hub server. It amends ADR 0027 (the local settings
file) and ADR 0032 (where the command line finds an address and a token). It needs the owner's acceptance.

## In-Force ADRs Reviewed

- 0026 (the test kit in the flow library): stays, for `fcon test`.
- 0027 (a project's files and answers): amended by 0065.
- 0032 (the API and its tokens): amended by 0065.
- 0057 (choosing how a connection signs in): the local run's part no longer applies.
- 0064 (commands that change data go through the server): followed.
