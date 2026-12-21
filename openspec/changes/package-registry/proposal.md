## Why

No flow reaches a server today except by hand: a developer records the catalog with
`fcon catalog record`, and a worker is pointed at a copy of the project's folder. Issue #64
settled how packages are built, kept, installed and switched (catalogue decision D-06; the owner,
30-Nov-2026, with review rounds 1 and 2). This change (issue #65) is its first build: a package
version becomes one file that the server keeps, with every library it was tested with (R2.1,
R2.2, R2.11, R2.12, R2.14, R2.16).

What people get. A developer builds one file and publishes it; the server keeps it, and keeps
every library it depends on at the exact version and hash that was tested, so a later install
can never pull something else. A team can publish from CI with a token that can publish and do
nothing else, so a leaked CI secret can't change what runs. A server that can't reach the
internet takes a file that carries its own libraries.

## What Changes

- **One package file.** `fcon build` writes `<package>-<version>.fcon`: the project's wheel,
  `pylock.toml` (every dependency at an exact version with its hashes, for Linux on both
  processor families) and a manifest (the catalog, the flow library's contract version, the
  name, version and summary). Its checksum is the file's SHA-256. A dependency with no Linux
  wheel for one of the two families is refused, naming it and the fix. `fcon build --bundle`
  puts the dependency wheels in the file too, for a server that can reach no package index
  (R2.14).
- **Publishing.** `fcon publish <file>` sends the file to the environment's server, which keeps
  it in its registry: the file is streamed, hashed as it arrives and stored chunk by chunk,
  never held whole in memory. The server reads only the manifest, within a size cap, and never
  unpacks or imports the package's code. It checks the size, the checksum, the description, the
  contract version (one this server supports) and the lock (every dependency pinned with a hash
  and a Linux wheel), then fetches each pinned library from the environment's configured package
  indexes only, checks its hash and keeps it; a bundled file's libraries are taken from the file
  behind the same checks. A publish that fails names the check, what is wrong and the fix.
- **The registry.** Files and libraries are kept in Postgres, in chunks, once per tenant, keyed
  by SHA-256, behind one small storage interface so object storage can replace it later. An
  upload is kept incomplete until its last step; one left incomplete for a day is removed by a
  scheduled job, so a publish that broke halfway can simply be repeated.
- **Version numbers are never reused.** Another file under a published version number is
  refused; the same file again is harmless.
- **Limits.** A file's size cap (500 MB unless set), a registry size quota per tenant (10 GB
  unless set) and a publish rate per token (20 an hour unless set); going over is refused,
  naming the limit. The size cap is an operator's setting (#64 point 2); the quota and
  the rate are an administrator's (round 1, the roles table).
- **Package indexes.** An administrator lists the environment's package indexes, PyPI unless
  set; an index's password is kept as a secret. Only the lock's versions and hashes are fetched,
  and any address written inside the lock is ignored, so no index can swap the code.
- **Who may publish.** An operator or anyone above (roles are ranked, so developers and
  administrators too), or an API token with the new scope **publish**, which can publish and
  nothing else. Publishing needs no reason in a protected environment, since it changes nothing
  that runs (round 1 asks a reason only for switch, withdraw and uninstall). Every publish, and every refusal, is
  audited.

Not in this change: installing, the load check, withdrawing and uninstalling (#67), and with
them `fcon publish --install`, so that nothing half-working ships (abdul s, 19-Dec-2026; a
comment on #65 asks the owner); switching
versions (#68); isolating hosts (#66); signing and promotion (#69); the dashboard's packages page
(R7.7, M1.1). `fcon catalog record` and workers hosting a project's folder stay as they are
until #67.

How we will know it is broken: one `fcon.registry` log line per publish (tenant, package,
version, checksum, outcome or the failed check, the request id; never a token or an index
password), and one per sweep of incomplete uploads. No new metric or alert; `docs/runbook.md`
gets entries for an unreachable package index, a full registry quota and the publish rate limit.

## Capabilities

### New Capabilities

- `package-registry`: a developer builds one package file and publishes it; the server keeps it
  and the exact libraries it was tested with, with its limits, its indexes and who may publish.

### Modified Capabilities

- `project-commands`: `fcon build` writes the one package file, and `--bundle` adds its
  libraries.
- `server-commands`: an administrator can give out a token that may only publish.

## Impact

- Code: `fcon_cli` (`fcon build` writes the file; `fcon publish`; `fcon tokens` gets the publish
  scope); `fcon_server` (the registry: storage, publish service, checks, index client, limits,
  the sweeper job; the API's publish route; rights for publishing); `fcon_sdk` (the manifest).
- Data: one migration that only adds: the registry's tables (package, published version, file
  chunk, library and its link to versions), the token's scope, the quota and rate counters.
- Docs: `docs/architecture.md` (the registry), `docs/runbook.md`, `docs/requirements.md` § 7
  (R2.1, R2.2, R2.11, R2.12, R2.14, R2.16; D-06 settled). ADR 0044 records #64's design.
- Size: one PR, over the usual 600 lines.
- Undoing it: the migration only adds; nothing that runs today uses the registry yet.
