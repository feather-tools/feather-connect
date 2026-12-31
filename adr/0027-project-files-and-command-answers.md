# 0027. A project's files, and one answer form for the project commands

- Status: accepted; amended by [0065](0065-a-flow-runs-only-through-a-hub.md) (no local settings file, no local run)
- Date: 2026-11-30
- Decision-makers: the project owner (accepted 30-Nov-2026)
- Decided in: issue #52's build (the SDK design, issue #49 points 4 and 7)

## Context and Problem Statement

Issue 49 names the files (`fcon.toml` in the package, `fcon.local.toml` git-ignored) and the
answer of every command (`--json` with a stable, documented schema; findings `{level, code,
where, message, fix}`; exit codes 0, 1 and 2), but not their layout. Developers, CI and AI agents
will write these files and parse these answers for years, so their shape is hard to change once
shipped. What does a project hold, and what does a command answer?

## Considered Options

- `pyproject.toml` holds the package's name and version; `fcon.toml` holds the contract and
  `[settings.<dataset or route>]`; `fcon.local.toml` the same tables plus `[secrets]`; every
  project command answers with one report (`schema`, `command`, `ok`, `exit_code`, `findings`,
  and the command's own fields), printed through the error helper or as JSON.
- Everything in `fcon.toml`, name and version included, and a format of its own per command.
- Environment variables only for local settings and secrets.

## Decision Outcome

Chosen option: the first, because the build needs `pyproject.toml`'s name and version anyway (no
second copy to drift), the settings tables use the names the engine and the catalog already use,
secrets have one local place that git ignores, and one report form lets a program read every
command the same way. The JSON form is documented in `docs/project-commands.md`; later versions
only add fields, and a change that removes or renames one raises `schema`.

### Consequences

- Good, because a project is a standard Python project with two small files beside it.
- Good, because CI and agents parse one form, and the exit code alone says fine, failing or used
  wrongly.
- Bad, because the `schema` number binds us: a field once shipped stays.
- Rejected the second option: two copies of the version; a parser per command. Rejected the
  third: the design names `fcon.local.toml`, and a local run's settings need a place.
