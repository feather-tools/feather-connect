# 0058. DuckDB through its own Python package, a file opened only for each block

- Status: accepted (the owner, 27-Dec-2026)
- Date: 2026-12-26
- Decision-makers: the project owner
- Decided in: issue #213 (`openspec/changes/connector-duckdb`)

## Context and Problem Statement

R13.3 asks for an embedded analytics database. DuckDB is a database in one file, run inside the
program that opens it; MotherDuck is DuckDB as a cloud service, reached through the same library
with an extension. Two things follow. The connector needs a new dependency. And DuckDB lets one
process write a file, or several read it, never both at once: a second process that opens it is
refused. Feather Connect runs each package's code in processes of their own, several at a time,
as different users of the machine (ADR 0046), and people open the same file with report programs.

## Considered Options

- The connector depends on DuckDB's own Python package (`duckdb`) and opens a file only while a
  block is written or a read takes its rows out. A busy file is waited for briefly, then the hub's
  own retries take over.
- One process of the hub owns each file and every read and write goes through it, or DuckDB's own
  client-server protocol.
- The file is kept open for a whole delivery or read.
- Writing Parquet files instead of a DuckDB file, or DuckLake, which needs a second database for
  its catalog.

## Decision Outcome

Chosen option: "DuckDB's own Python package, a file opened only for each block". It adds no
process or service to run, a file is free between blocks for the next writer or a report, and the
file's own lock is what keeps two writers apart, whichever processes they are.

`duckdb` is the package DuckDB's makers publish on PyPI (MIT, built for Python 3.14, released
several times a year). It is a dependency of the connector package alone, never of the server, the
command line or the library. Its version is kept under the next minor one (`<2.1`), since
MotherDuck refuses clients newer than it supports (up to 2.0.1 when this was written).

### Consequences

- Good, because two workers' processes on one machine can write to one file: the second waits.
- Good, because nothing new runs beside the server and its workers.
- Bad, because the file lives on one machine: workers on other machines can't reach it, and a file
  on a network drive depends on that drive's locks, which DuckDB itself warns about. MotherDuck is
  the answer there.
- Bad, because a program that keeps the file open for longer than the hub's retries (about half an
  hour) makes deliveries fail, until an operator closes it and retries them.
- Bad, because opening and closing a file for every block costs a little time per block.
- Bad, because MotherDuck needs an extension that DuckDB downloads when the worker runs, from
  `extensions.duckdb.org`: compiled code outside `uv.lock` and the audits of our dependencies. DuckDB
  loads only one its makers signed. A file connection loads none.

## More Information

The record of changes is ADR 0042's, in the same DuckDB database. A process that owns the file
was rejected for now: it is a service to run and secure, and MotherDuck already is one. A file
that is not there is never created, so a worker on the wrong machine fails instead of filling a new
file nobody reads.
