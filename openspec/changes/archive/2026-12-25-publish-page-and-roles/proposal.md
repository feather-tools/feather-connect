## Why

A new package file still reaches the server only through the command line, with a token (#189). The
person who does it is the administrator or an operator: a developer has no access to the hub's
servers, and hands over the built file (the owner, 25-Dec-2026). That person should be able to put it
there from the dashboard, where they already install it and switch it on. By the same rule the
server's developer role has no one to serve (#190): on a test server a developer is given the
operator role, on production nothing.

## What Changes

- **Publish a package** (operator and above, #189), on the Packages page. It takes a file built with
  `fcon build --bundle` and publishes it through the service `fcon publish` uses, so the checks, the
  limits, the words of a refusal and the audit record are the same. The page then goes to the
  package, with Install and Switch as before.
- **Install it now**, a choice in that form, as `fcon publish --install`. When the install is refused
  the version stays published, and the page says why.
- A large file is written to disk as it arrives, never held in memory, under the same size limit. A
  second press publishes nothing twice. It works with scripts off.
- **Three roles** (#190): viewer, operator and administrator, plus the two rights beside them. Checking
  a project against an environment and recording a version's catalog become an operator's.
- **Developers become operators.** The upgrade gives the operator role to every user and token that had
  the developer's, each with its audit record. Nothing makes a new developer: the commands and the
  pages refuse it and say to give the operator role.

Not in this change: building a package on the server; a publishing token for a build pipeline, which
exists (`fcon tokens add --publish`); the menu by role (#114), which only gets its Build group's role
from here; removing `developer` from the database's own rules, which waits for a later release.

How we will know it is broken: a refused publish is logged and audited as the command's is, with its
check and the request id; an upload cut off or stopped, or refused because others are arriving, is
logged once. Nothing new to measure, and no new alert; the runbook's entries on a failed publish gain
the page.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `users-and-access`: three roles; developers become operators.
- `server-commands`: the tokens' roles.
- `package-registry`: publishing from the Packages page.

## Impact

- `fcon_server`: the Packages page's form and its route; reading the uploaded file's package and
  version; the gate reads a form token from the start of an upload without reading the file; the rights
  table and the roles.
- `fcon_cli`: `fcon users add`, `fcon users set-role` and `fcon tokens add` refuse the developer role.
- Data: one migration that only updates rows: users' and tokens' roles.
- `deploy/compose.yaml`: a volume where the server keeps a file while it arrives, since its `/tmp` is
  memory.
- Docs: `docs/server-commands.md`, `docs/deploy.md`, `docs/architecture.md`, `docs/runbook.md`,
  `docs/requirements.md` § 7 (R7.7, R10.2), the SAP product feed project's README.
- Undoing it: the form can go back out. A developer made an operator stays one: the previous version
  knows the role, and the audit log says who was changed.
