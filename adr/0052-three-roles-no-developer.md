# 0052. Three roles: the developer role is retired (amends ADR 0016 and ADR 0032)

- Status: accepted (the owner, 25-Dec-2026); amended by [0068](0068-one-starting-schema.md) (a stored developer role is
  no longer read)
- Date: 2026-12-25
- Decision-makers: the project owner
- Decided in: issue #190

## Context and Problem Statement

ADR 0016 ranks four roles: viewer, operator, developer, administrator. Developers have no access to
the hub's servers: they develop and test on their own machine and hand the built package file to an
administrator, who publishes, installs and switches it on (the owner, 25-Dec-2026). The developer role
then has no one to serve, and only two rights still need it: checking a project against an
environment, and recording a version's catalog.

## Considered Options

- Three roles; developers become operators.
- Keep the developer role for a team's own test server.
- Rename the developer role.

## Decision Outcome

Chosen option: "three roles". A developer who needs a test server is given the operator role there,
which is everything needed to test a package; a production server gives them nothing. The two rights
become the operator's. The upgrade makes each developer user and token an operator's, and audits each.
The rest of ADR 0016 (one role, two grants, one rights check) and of ADR 0032 (a token is never an
administrator's) stands.

### Consequences

- Good, because there is one role fewer to explain, and none that suggests developers belong on a server.
- Good, because no one gains a right by the change of their role: an operator ranks below a developer.
- Bad, because every operator can now record a catalog and check a project.
- The database's rules allow `developer` until a later release removes it (ADR 0010).
- Rejected: keeping it for test servers (a second name for the operator's rights); renaming it (still a
  rank with nothing of its own).
