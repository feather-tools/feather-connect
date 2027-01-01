## Why

Nothing has been released yet, and no database has to be kept (the owner, 29-Dec-2026). A new database is still
made by 42 migrations, with columns nothing uses, and the code still reads what only versions never released
could have written (issue 266). Production should start from a clean system.

## What Changes

- One starting schema replaces the 42 migrations. A comparison proves that it makes the same database, apart
  from what was changed on purpose.
- **BREAKING:** a database made before it can't be upgraded. `fcon db upgrade` says so, and to make it again.
- **BREAKING:** the earlier words of approval rules and modes (`price below 1.00`, `always`, `per-record`) are
  refused like any other text that is no rule or mode. Only the symbols and today's modes are read.
- The developer role is gone altogether: `--role developer` is refused as any unknown role is, with the roles
  there are.
- The check for packages built with an earlier flow library goes.

The owner, 01-Jan-2027, on when: all of it now; the builds still to come add their migrations on top.

How we will know it is broken: CI's comparison names each thing that differs; `/readyz` and `fcon db status`
say whether a database is behind, as before.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `approvals`: a rule is written with symbols alone.
- `users-and-access`: a role that is none of the three is refused; no upgrade from the developer role.

## Impact

- Code: `fcon_server.store.migrate`, the engine's tasks, claims and sweeper, `fcon_server.users.rights`,
  `fcon_sdk.core.gate`, `scripts/compare_schemas.py`, `scripts/check_migrations.py`.
- Every development, worktree and trial database is made again.
- Not here: holds from before the approval gate, which #209's build of approvals as one flow removes.
