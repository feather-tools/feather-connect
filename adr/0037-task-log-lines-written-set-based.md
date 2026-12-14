# 0037. Task log lines: one table, written set-based by the worker, without an audit record

- Status: accepted
- Date: 2026-12-14
- Decision-makers: the project owner (accepted 14-Dec-2026)
- Decided in: issue #86, basic-dashboard design decision 1

## Context and Problem Statement

The dashboard shows a task's log and a run's whole log (R7.4, R7.21), from the product's own
stored data (R7.15). The owner's Q1 A keeps the lines in one table, written by the worker in small
batches, within the cap of 10,000 lines per task, masked as today. Convention 14 writes rows
through the store's helpers, which write an audit record for each; a task can log thousands of
lines, and an audit record per line would double every write for no reader.

## Considered Options

- Write the lines set-based (`copy_rows`, `tx.stamp()`), with no audit record, as sealing writes
  record blocks (ADR 0022).
- Write each line through the store's `insert`, with its audit record.
- Keep the lines outside the database (the worker's log output, shipped elsewhere).

## Decision Outcome

Chosen option: "set-based, with no audit record", because a log line is itself a record of what
happened, it is only ever added, and its row carries convention 12's created stamps.

- `fcon.task_log_line` rows are only added; nothing updates them. #37's retention deletes old
  lines in bulk, as it will record blocks.
- Only the worker writes them, in batches of up to 100 lines, in short transactions of their own.

### Consequences

- Good, because a line costs one row, written with up to 99 others in one statement.
- Good, because the lines live with the runs they describe, behind the same tenant filter.
- Bad, because convention 14 gains a third exception beside record blocks and the engine's own
  moves: the code review checks that no other table is written without its audit record.
- Rejected: an audit record per line, which doubles the writes of the busiest table for no reader.
- Rejected: lines outside the database, which R7.15 rules out and which a page cannot filter by
  tenant.
