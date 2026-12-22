# 0046. The worker runs as root with four rights and starts each package host as a user of a fixed pool (amends ADR 0015)

- Status: accepted (the owner, 22-Dec-2026)
- Date: 2026-12-20
- Decision-makers: the project owner
- Decided in: issue #64, point 8, with review rounds 1 and 2 (catalogue decision D-06); built
  from issue #66

## Context and Problem Statement

ADR 0015 says the image "runs as an ordinary user", and every container of the standard setup
drops every capability. A package host (ADR 0031) then runs as that same user: package code can
read the worker's process, whose environment holds the database password, and every other host's
processes and folders (R2.17). ADR 0045 point 8 says each running host has its own
operating-system user from a fixed pool, drops every capability, and has limits, and that a
worker that can't switch users refuses to start in production unless `FCON_HOSTS_UNISOLATED` is
on. Switching users needs a process with the right to do it, which ADR 0015's image does not have.

## Considered Options

- The worker runs as root with only `CAP_SETUID`, `CAP_SETGID`, `CAP_CHOWN` and `CAP_KILL`, and starts each
  host as a user of a pool made in the image; the host drops every capability and sets "no new
  privileges" itself.
- A container, or Linux namespaces, per host.
- Each host started through `setpriv` or `capsh`.
- Keep running hosts as the worker's user.

## Decision Outcome

Chosen option: "the worker runs as root with four rights and switches each host to a pool user",
because it keeps hosts apart with the kernel's own user checks, needs nothing beyond the one image
and Compose (ADR 0015), and the standard library does the switch. In short:

1. The image holds the users `fcon-host-1` to `fcon-host-N` (N = 8, a build argument), each
   with a group of its own, and sets `FCON_HOST_USERS` to N. A worker with it set runs its hosts
   isolated or refuses to start, unless `FCON_HOSTS_UNISOLATED` is on.
2. This amends ADR 0015: the image's default user stays the ordinary user `fcon`, and the server
   and the upgrade keep running as it; the worker's container runs as root, with every capability
   dropped but `CAP_SETUID`, `CAP_SETGID`, `CAP_CHOWN` and `CAP_KILL`, keeps `no-new-privileges`,
   and runs an init process. The worker drops any other capability it was started with.
   `CAP_KILL` adds no real power to `CAP_SETUID`, which could already become any user.
3. A host is started as a free pool user, with no extra groups and private files by default, in a
   private folder; it sets its limits, "no new privileges" and an empty capability set before
   importing any package code, and refuses tracing (not dumpable). Before a pool user is given to
   the next host, and to stop a host, the worker itself kills every process of that user; a
   process run as the user then empties its folder. A user whose processes outlive the kills goes
   out of service.

### Consequences

- Good, because one package can no longer read another's process or folders, nor the worker's
  database password, on a production worker.
- Good, because the rights the worker holds are four, named, and checked at its start by the
  same steps `fcon worker --check-isolation` prints.
- Bad, because a worker container now runs as root: a flaw in the worker's own code runs with
  those four rights.
- Bad, because a runtime that forbids switching users (some cloud hosts) needs
  `FCON_HOSTS_UNISOLATED`, shown on every dashboard page and audited.
- Bad, because hosts still reach the network (an M1 limit).

## More Information

Rejected: a container or namespaces per host (a runtime or privileges the image doesn't have,
against ADR 0015); `setpriv` or `capsh` (another binary in the image); hosts as the worker's user
(package code reads the database password); a process run as the pool user killing that user's
processes (review round 3: the host's own processes, of the same user, can kill or stop it). ADR
0015 itself is not edited; this ADR amends it.
