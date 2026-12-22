## Context

Issue #64 (D-06) is the agreed packaging design, with review rounds 1 and 2 (the owner,
30-Nov-2026); this change builds its first part, issue #65. Today `fcon build` writes a wheel and
a catalog file into `dist/`, `fcon catalog record` records the catalog, and a worker hosts a copy
of the project's folder (`fcon worker --package <dir>`). The catalog's own table
`fcon.package_version` holds what each recorded version declares, with the checksum of its
definitions: it is the catalog's record, written from code, not a store of files. Both stay as
they are until #67 installs from the registry.

The rule for every choice here is the owner's for #64 and the user's for this build: the simpler
option wherever it meets the requirements, and secure.

```mermaid
flowchart LR
  dev["Developer or CI<br/>fcon build, fcon publish"] -- "the package file, streamed (HTTPS, token)" --> api["fcon server<br/>publish route"]
  api -- "chunks, versions, libraries" --> pg[("Postgres<br/>registry tables")]
  api -- "each pinned library, by name, version and hash" --> idx["Package indexes<br/>PyPI or the team's own"]
  sched["Scheduler's leader<br/>sweeper job"] -- "removes uploads left incomplete for a day" --> pg
  admin["Administrator<br/>on the server's machine"] -- "indexes and limits" --> pg
```

## Goals / Non-Goals

Goals: the package file; publishing it with every check of #64 point 3; the registry in Postgres
behind one storage interface; libraries fetched only from the configured indexes, or taken from a
bundled file; the limits; the publish token; the sweeper; audit.

Non-goals: installing, the load check, withdrawing, uninstalling and `fcon publish --install`
(#67); switching (#68); host isolation (#66); signing, promotion and downloading a version's file
(#69); removing a library no kept version uses (it can't happen before #67 removes versions); a
dashboard page (R7.7, M1.1).

## Decisions

### 1. The package file is a zip with fixed names

`<package>-<version>.fcon` is a zip archive holding `manifest.json` (name, version, summary, the
flow library's contract version, the catalog), `pylock.toml`, the project's wheel, and, with
`--bundle`, `libraries/<wheel files>`. The server reads `manifest.json` and `pylock.toml` only,
each within a size cap (1 MB), from a file of at most 1,000 entries, and never extracts the
wheel or a library. The file's checksum is its SHA-256.

Rejected: a tar file (a wheel is already a zip, and Python reads one member of a zip without
reading the rest); the manifest as a separate file beside the wheel (two files to keep together,
against "one file").

### 2. The lock is uv's, exported as `pylock.toml`

`fcon build` runs `uv lock` and `uv export --format pylock.toml`, which pins every library at
one version with its hashes for every platform; the build then checks that each library has a
wheel for Linux x86-64 and for Linux ARM64 (or one for any platform), and refuses, naming the
library, when one is missing (#64 round 1, level 3). `--bundle` downloads those wheels from
the addresses in the lock, on the developer's machine, and checks each hash before putting it in
the file.

Rejected: `pip lock` (it locks for one platform at a time); resolving at publish (the server
would choose versions, against R2.11).

### 3. One streamed request per publish

`fcon publish <file>` computes the file's SHA-256, then sends the file as the body of one
request to the server's API (`PUT /api/packages/<package>/<version>`), with the checksum in a
header and the length declared. The server refuses a length over the size cap before reading,
creates the version row marked incomplete, writes the body in 1 MB chunks, each in its own short
transaction, hashes as it reads, and compares the hash with the header at the end. It then reads
the manifest and the lock from the stored chunks, runs the checks, fetches the libraries and
marks the version published in one short last transaction. A publish that breaks at any point
leaves an incomplete version that nothing uses, and the same command can be run again: a new
attempt replaces an incomplete version of the same number and checksum.

Rejected: a multipart form (parsed and buffered by the framework); a resumable upload in parts
(more states and an API to keep, for files that are small after #64 kept libraries out of them).

### 4. The registry's tables

All in schema `fcon`, each with the tenant and the stamp columns (conventions 11, 12 and 14):

- `stored_file` (sha256, size, is_complete) and `stored_file_chunk` (sha256, number, bytes): the
  storage, one copy of a file per tenant (round 1: nothing shared across tenants);
- `package` (name) and `published_version` (package, version, checksum, summary, contract, state,
  published_at): the versions, with `state` one of incomplete, published, installing, installed,
  refused and withdrawn, all six from the start so #67 adds no value to the check (round 2);
- `package_library` (sha256, file name, name, version) and `published_version_library` (the
  link): the libraries, each stored once per tenant.

The storage sits behind one interface, `RegistryStorage` (write a stream, read a file, remove a
file), with a Postgres implementation, so object storage can replace it (#64 point 2). Storing a
library and, later, removing an unused one take a lock on the same `package_library` row (round
1).

Rejected: adding the registry's states to the catalog's `fcon.package_version` (it would list
versions no one has installed as recorded in the catalog, and its checksum is of the
definitions, not of the file).

### 5. Libraries are fetched during the publish, from the indexes only

After the file is stored, the server asks each configured index's simple API (PEP 691 JSON,
PEP 503 HTML otherwise) for each library of the lock, in order, takes the file whose name and
SHA-256 are the lock's, downloads it with a size cap and a timeout, checks the hash and stores
it. Library names must be Python project names, and a page is asked only under the index's own
address. The index's own host may be on a private network (a company's index, listed by an
administrator); any other host an index sends the server to must be public, unless the server
reaches the outside through a proxy, which then decides (review rounds 1 and 2). Any address
written in the lock is ignored; the download address is the one the index gives
for that file, so a file the index serves from its own file host is found (PyPI serves its
files from another host). A library already kept by the tenant is not fetched again. A bundled
file's libraries are taken from the file, behind the same checks. The command waits for the
answer, so it gets the outcome in one step.

Rejected: a background task with a status to poll (a second state machine and a command to wait
on it, for a step that takes seconds to minutes); trusting the lock's addresses (an index could
then be bypassed, against round 1).

### 6. Indexes and limits are the tenant's, set by an administrator on the server's machine

`fcon registry indexes add | remove | list` and `fcon registry limits` run on the server's machine
like `fcon users` and `fcon tokens`, as an administrator (round 1's roles table), and every change
is audited. An index's password is sealed with the secrets key, as connection secrets are (ADR
0036), and is never shown again. Defaults: PyPI, a 500 MB file, a 10 GB registry, 20 publishes an
hour a token. The quota is checked by adding up the tenant's stored files under a lock on the
tenant's registry row, adding up every chunk kept, complete or not, and checked against a
publish's declared length before a byte is read; the rate by counting the token's publish
attempts in the last hour, refused and cut-off ones included (`publish_attempt`, a row per
attempt), so broken-off uploads can't fill the disk (review round 1).

Rejected: `FCON_*` environment variables (a change would need a restart and would go unaudited,
against round 1's audit of the index list); counters on the token's and tenant's rows (round 2
allows them, but a count of what is stored and of attempts is always right and needs no reset).

### 7. The publish token is a token with a scope

`fcon.api_token` gets a `scope` column, `all` for every existing token, or `publish`. A
publishing token can be made only for a user who may publish, acts as an operator, and the
rights check refuses it every action but publishing, saying it may only publish. Publishing needs
an operator or above (roles are ranked; abdul s, 19-Dec-2026) and no reason in a protected
environment.

Rejected: a separate kind of credential (a second check to keep in step with the first).

### 8. The sweeper removes incomplete uploads

A sweeper job, run by the scheduler's leader with the others (#43), removes every version and
stored file left incomplete for more than a day, one per transaction, logged under
`fcon.registry`.

## Threats (security-baseline)

- A stranger or a viewer publishes code: the route needs a token or session of an operator or
  above, or a publishing token; refused and audited (tests: a viewer's token, no token).
- A leaked CI token changes what runs or reads data: a publishing token can only publish; it can't
  install or switch, so nothing runs (test: every other route refuses it).
- A hostile file exhausts the server: the declared length is checked before reading, the body is
  streamed in chunks, the manifest and lock are read with caps, the zip's entries are counted,
  nothing is extracted (tests: an oversized file, a manifest over its cap, a zip bomb).
- A hostile index or lock swaps a library: only the configured indexes are asked, the lock's
  addresses are ignored, every library's hash must be the lock's (tests: a wrong hash, an address
  in the lock).
- A publish floods a tenant's storage: the quota and the token's rate (tests: both refusals).
- An index's password leaks: sealed, never shown, never logged or audited (test: the listing).
- One tenant reads another's files: every row and query carries the tenant; files are kept per
  tenant (test: the same file published by two tenants is kept twice).

## Risks / Trade-offs

- A publish of a package with many libraries holds one request open while they download; the
  command waits up to 15 minutes. A slow index makes a slow publish, never a half-kept version.
- Postgres holds the files, so the database grows by what is published; the quota bounds it, and
  object storage can replace the storage later.

## Migration Plan

One migration that only adds: the six tables and `api_token.scope` with a default. Undoing the
change leaves the tables unused; nothing that runs today reads them.

## Open Questions

None for the build; the points put to the owner are in the comment on #65.
