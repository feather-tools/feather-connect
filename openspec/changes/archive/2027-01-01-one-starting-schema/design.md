## Context

The owner decided the scope on 29-Dec-2026 (issues 209 and 266) and the time on 01-Jan-2027: now, with the
builds still to come adding migrations on top.

## Goals / Non-Goals

**Goals:** a new database as before, from one file a person can read; no code for versions never released.

**Non-Goals:** holds from before the approval gate (#209's approvals as one flow); any new table or column.

## Decisions

### 1. The starting schema is dated just after the last migration it replaced

A new database applies its files in name order. Dated today, a migration a branch wrote yesterday would run
before the tables it changes exist.

### 2. The comparison reads Postgres's own catalog, not the text of the files

Each thing is listed by the text Postgres gives for it, so two ways of writing one thing read the same. Besides
what the issue names, it lists triggers, functions, sequences, how tables are split and stored, and the rows an
upgrade writes. The order of columns is left out: the new file puts them in a better one.

What changed on purpose is listed with what it became, so a mistake in the same place still fails.

### 3. The old migrations are read from git, at one commit

The product holds no copy of them. The exception in `check_migrations.py` is tied to the same commit, so a
migration merged after the starting schema was written can't be dropped unseen.

### 4. What goes from the tables

- `task.interval_at` and `task.waits_for_task_id`: nothing set them. A run queued behind another is found by
  its flow, slice and kind.
- `record_block.location` and `snapshot_block.location` (the owner, 01-Jan-2027): one value only. Object
  storage (R3.16) adds what it needs.
- The index `run_flow_id`: `run_flow_created_at` starts with the same columns.
- What was optional only for rows of earlier versions is required: a token's user, a worker's isolation.

## Risks / Trade-offs

- [A branch with a migration in the old chain's style] → its file comes after the starting schema and runs on
  top, unless it changes a column that went.
- [Undoing it] → revert the merge, and make the databases again.
