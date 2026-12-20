# 0042. A database connector keeps a record of its changes in the operator's database

- Status: accepted
- Date: 2026-12-20
- Decision-makers: the project owner
- Decided in: issue #121 (`openspec/changes/connector-postgres`)

## Context and Problem Statement

A delivery can be reversed only when its destination can undo what it wrote (deliveries spec,
"An operator reverses a delivery"). A table row that a delivery changed or removed can be put
back only from its state before the write, and the hub keeps the records it sent, not the rows as
they were in the other system. The Postgres connector (#121) needs that state, and the database
connectors after it will too. Appending also needs a way to know that a block sent again was
already written, without a key on the table.

## Considered Options

- A change table in the operator's database, `fcon_change` unless the connection names another,
  written by each block in the same transaction as the rows: each change's idempotency key, the
  delivery, the table, the row's key, the operation and the row as it was before; kept 30 days.
  The operator creates it from SQL that ships with the package.
- The rows as they were kept in the product's database, sent back by the hub for a reverse.
- No reverse for database destinations; append made safe only by a key the table must have.
- The change table created by the connector itself, the first time it writes.

## Decision Outcome

Chosen option: "a change table in the operator's database, created by the operator". It is
written in the same transaction as the rows, so the record and the rows can never disagree, and a
block sent again finds what it already wrote. Keeping it in the operator's database keeps their
data in their database (convention 16: package code never reaches the product's store). The
operator creating it means the write side's user needs no right to create tables.

### Consequences

- Good, because a delivery to Postgres can be reversed for 30 days, and append is safe to repeat
  without a key on the table.
- Good, because the product's database and its retention are unchanged.
- Bad, because every write stores the row before it, in the operator's database, for 30 days.
- Bad, because the operator has one more step when setting up a connection; the self-check says
  when the table is missing and how to create it.

## More Information

The product's database option was rejected: it would hold copies of the operator's rows, and
the hub would need a new protocol to send them back. Creating the table automatically was
rejected: it needs a right the write user should not have (least privilege, R13.20).
