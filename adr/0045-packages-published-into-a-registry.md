# 0045. Packages are one file published into a registry in Postgres, then installed and switched on without a restart

- Status: accepted (the owner, 22-Dec-2026)
- Date: 2026-12-19
- Decision-makers: the project owner
- Decided in: issue #64, points 1 to 8 with review rounds 1 and 2 (catalogue decision D-06); built from issue #65

## Context and Problem Statement

The SDK lets a developer write, test and build a package, and the engine runs a package version
in a host of its own (#42, #49). Nothing said what the built file is, where the server keeps it,
how it is installed and switched on without a restart, how it moves between environments, how
it is signed, and how far its code is kept apart (R2.1 to R2.21). The owner's rule for the
design: the simpler option wherever it meets the requirements.

## Considered Options

- One file (the wheel, `pylock.toml` and a manifest) published into a registry kept in Postgres
  with every pinned library; installed by a worker from the registry alone; one switched-on
  version per package.
- A plain wheel, resolved at install.
- The lock alone, each worker downloading from the index at install.
- Every library always bundled in the file.
- A container image per package.

## Decision Outcome

Chosen option: "one file published into a registry in Postgres", because only it installs
exactly what was tested (R2.11) with no index needed at install, and adds no service beside
Postgres (ADR 0015). In short:

1. `fcon build` writes one file: the wheel, `pylock.toml` (every library at one version with its
   hashes, for Linux on both processor families) and the manifest; its checksum is the file's
   SHA-256. `--bundle` adds the libraries, for a server that reaches no index (R2.14).
2. The registry is in Postgres, per tenant, behind one small storage interface: files in chunks
   keyed by SHA-256, each kept once per tenant. A publish writes in small transactions to a
   version marked incomplete; a sweeper removes one left for a day. Libraries come only from the
   environment's configured indexes, at the lock's hashes; addresses in the lock are ignored.
   A file's chunks are written set-based and never audited (the audit log would otherwise hold
   the code); the file's row and the version's are audited.
3. Publish and install are two steps. Publishing checks the size, checksum, description,
   contract version and lock, and reads only the manifest, never the code. Installing runs on a
   worker, which builds the environment offline and loads the package in a host; its answer is
   untrusted (names checked against the package, JSON with caps). Every flow starts off.
4. A package has at most one switched-on version per environment, on one state row; a switch
   takes effect once a host of the new version has started on a worker, and the old version
   serves until then. Going back is a switch to a version that has served.
5. Promotion copies the file between environments by its checksum, with two credentials.
6. Signatures are the team's own Ed25519 keys, over the file's SHA-256, in a `.sig` beside it;
   an environment can require them, checked at install and again at switch-on.
7. A token can be limited to publishing. A version number, once published, stays taken.
   Withdrawing and uninstalling follow the rules of #64 point 7.
8. Each running host has its own operating-system user from a fixed pool, drops every
   capability, and has limits on memory, processes and open files; a worker that can't switch
   users refuses to start in production unless `FCON_HOSTS_UNISOLATED` is on.

The builds: the registry and publishing (#65), isolation of hosts (#66), install, uninstall and
withdraw (#67), switch (#68), signing and promotion (#69).

### Consequences

- Good, because what is installed is what was tested, byte for byte, and no deploy waits on an
  outside index once a version is published.
- Good, because one backup restores code and catalog together, with no second store to run.
- Good, because the server never runs package code, and a publish-only token can't change what
  runs.
- Bad, because Postgres holds the files, so the database grows with what is published; a quota
  bounds it, and the storage interface lets object storage replace it later.
- Bad, because a package with no Linux wheel for one of its libraries can't be built, on either
  processor family.

## More Information

Rejected: a plain wheel resolved at install (could install other versions than were tested); the
lock alone (every worker needs the index; an index outage blocks a deploy); every library always
bundled (files of 100 to 200 MB uploaded again per version); a container image per package (an
image registry and a runtime, against ADR 0015); a disk beside the server or object storage now
for the registry (a second thing to back up or run); a version per flow (two hosts for one
package); Sigstore or GPG for signing (the internet and an identity provider; heavy on Windows).
ADR 0015's amendment for the worker's user switching comes with #66.
