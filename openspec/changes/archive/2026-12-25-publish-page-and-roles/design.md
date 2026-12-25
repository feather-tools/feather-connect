## Context

Publishing is one service, `fcon_server.registry.publishing.publish`, which takes the package, the
version, the checksum, the length and the bytes as they arrive. The API's route knows the first four
before the body, from the address and headers `fcon publish` made by reading the file. A browser with
scripts off sends only a form: a token field, a checkbox and the file. The gate in front of every page
(`fcon_server.gate`) reads a form whole, in memory, to check its token. In the standard setup the
server's disk is read-only and its `/tmp` is memory.

Roles are ranked in one place, `fcon_server.users.rights`, and kept as text in `fcon.user` and
`fcon.api_token`. The owner agreed both designs on the issues (#189, #190) on 25-Dec-2026.

```mermaid
flowchart LR
  b["Browser:<br/>operator, administrator"] -->|"form: token, choice, file"| g["gate: session,<br/>token from the form's start"]
  g --> p["Packages page's route"]
  p -->|"as it arrives, under the cap"| d[("temporary file<br/>on disk")]
  d --> f["registry: read package,<br/>version, checksum"]
  f --> s["registry: publish"]
  c["fcon publish"] --> a["API"] --> s
  s --> pg[("Postgres")]
  p -->|"Install it now"| i["registry: install"] --> pg
```

## Goals / Non-Goals

Goals: the same service, checks, limits and words as the command; no uploaded file in memory; no
upload that waits or fills the disk without end; nobody a developer, before or after the upgrade.

Non-goals: progress of an upload (it needs a script); resuming a broken one; building on the server.

## Decisions

### 1. The gate reads the token from the start of an upload, and only on the page that takes one

The form's token is its first field. For a `multipart/form-data` POST to a path on a short list
(the Packages page), the gate reads only until that first field is complete, at most 64 kB, checks it,
and hands the route what it read followed by the rest as it arrives. A form whose first field is not
the token is refused as every form without one is. Everywhere else a multipart form is refused
before it is read. An ordinary form has a size limit, 1 MB, counted as it arrives, the sign-in page's
too; one over it is answered with a page that says so (413). Webhooks and the API keep their own limits.

Rejected: the route checking the token itself (one page outside the gate, where the next one is
forgotten); the token in the address (it lands in logs and history); reading the form whole (500 MB
in memory for each press).

### 2. The file goes to a temporary file, then through the same `publish`

The package and version are inside the file, and the checksum is known only once it has all arrived,
so it is written to a temporary file that is gone when the request ends, whatever happens. A service
beside `publish` (`registry.publishing_files`) reads the package and version with the reader the
command uses, hashes the file, and calls `publish`. A file it can't read is refused, audited and
logged in the same form.

The order: the caller's right, before any of the file is read; the size, while it arrives, against
the registry's cap; then everything `publish` checks. A file over the cap is no longer written, and
the rest of it is thrown away as it arrives, up to 1 GB, because a browser shows no answer
to a form it is still sending. Past that the connection is closed.

In the standard setup the server gets a volume for these files, named by `TMPDIR`; its `/tmp` stays
memory.

Rejected: straight into Postgres under a made-up name, renamed after (a second way for a file to be
kept, with its own cleaning up); a script that hashes and sends to the API (it does not work with
scripts off, and pages have no token); a setting of our own for the folder (`TMPDIR` is what
Python and every host already use).

### 3. An upload can't hold the server

Two uploads are received at once by a server; a third is refused with 503, to try again in a few
minutes. An upload that sends nothing for 60 seconds, or takes over an hour in all, is ended, so
none holds its place for ever.
The files received are published one at a time, so a second press while the first is being published
finds it published; a publish waits 15 minutes for the one before it, then is refused as above. The
registry alone does not give that: a second publish takes over a first that is unfinished, as one cut
off is, and two at once could both fail (found by the verifier).

The rate, 20 publishes an hour for a person, is counted by `publish` as before.

Rejected: no limit (each upload may take 500 MB of disk, and an operator's session can open many); a
queue (a page that waits with nothing to show).

### 4. After a publish, the package's page

A publish answers with a redirect to the package's page, which says the version is published, or was
already. The address names the version, and the page says so only when the package has it published.
With "Install it now" the install is asked for as the Install button does: the page refreshes until a
worker has installed the version or refused it with its reason, and offers Install again. An install
refused before it starts (a withdrawn version published again) answers the package's page with the
reason, and that the version is published. Nothing is undone.

### 5. The developer role leaves the code; the upgrade changes the rows

`Role` has three values. The two actions that needed a developer, checking a project and recording a
catalog, need an operator. One function reads a role someone gives (a form, a command) and refuses
`developer` in these words: "the developer role is retired: give the operator role instead". Another
reads a role the database keeps, and takes `developer` as an operator's: during an upgrade the
previous version may still write one after the rows were changed, and that person must still get in,
with no more rights than intended.

The API makes no user and no token, so it has nothing to refuse.

Rejected: the role kept in the code but hidden (every check would still have four ranks to think
of); an error on a role read as `developer` (a person locked out by the order two servers stop in).

### 6. The migration audits each user and token it changes

One file, two statements. Each updates the rows with the role `developer` and, from what that update
returns, writes one audit record per row, in one statement: who, `system:migration`; the row before and
after, without its password's or token's hash, as the store writes them; and the reason. Times are
the runner's clock. The ids come from Postgres's `uuidv7()`, since a migration has no `new_id()`; they
are the same kind and sort the same. It crosses tenants, as an upgrade does.

The `CHECK` constraints keep allowing `developer` until a later release (convention 15).

Rejected: no record (a change of someone's rights that the audit log does not show); one record for
all (the audit page narrows by item, and would not find it from the person).

## Threats (security-baseline)

- A viewer, or a stranger, posts a file: the gate asks for a session, the service for an operator,
  before the file is read; refused and audited (tests: each).
- Another site makes an operator's browser publish: the Origin and the form token, checked before the
  file is read (tests: a wrong token, none, a token after the file, another Origin).
- A file is sent to a page that takes none, or a form is over its size limit: the gate refuses it
  (tests: with and without a session, with the token in a header).
- An operator, or a session taken over, fills the disk or memory: the cap is enforced on the bytes as
  they arrive, not on a length they declare; two at once; a stalled upload ends; the file is gone with
  the request; publishes an hour and the quota as before (tests: each).
- A file made to harm the reader: the server reads only its description and lock with the bounded
  reader `publish` uses, never unpacks or runs it; its own name is never used as a path or shown
  (tests: no zip, a zip with a huge directory, a file with another's name).
- A refusal repeats what the file holds: escaped by the templates (test).
- A page link claims a version is published: said only when it is (test).
- The role change gives someone more: an operator ranks below a developer, so nobody gains a right
  they lacked; every operator gains two that only read or that record a catalog (test: the rights table).
- A form is sent by hand with `role=developer`: refused by the one function (tests: users, tokens,
  the commands).

## Risks / Trade-offs

- A browser shows no progress but its own while a large file is sent.
- A temporary file and the registry both hold the file for a moment: 1 GB for the largest, twice that
  for two.
- A person made an operator by the upgrade stays one if the upgrade is undone.

## Migration Plan

The upgrade step changes the rows before the new server starts. The previous version runs on the
changed rows: it knows the operator role. An administrator who wants a former developer to have less
sets their role on the Users page; the audit log lists them, by `system:migration`.

## Open Questions

None.
