# ADR Review Manifest

- Status: completed
- Review date: 2026-12-30

## Review Summary

No new decision in this change. The API's two new routes follow ADR 0032, and the command follows
convention 22 (ADR 0064). The decision that a flow runs only through a hub server, which changes
ADR 0027's and ADR 0032's local-run parts, comes with the second pull request of issue 271.

## In-Force ADRs Reviewed

- 0015 (one image for every role): the development hub uses it as it is.
- 0027 (a project's files and answers): unchanged here.
- 0032 (the API and its tokens): followed.
- 0046 (package hosts apart): the development worker keeps the same rights.
- 0064 (changes go through the server): followed.
