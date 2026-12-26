# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-26

## Review Summary

One new ADR, 0058, for the new dependency on DuckDB and how a file is shared by processes; it
waits for the owner's acceptance with the proposal and specs. 0057 is taken by issue 210's
branch. The rest is in `design.md`.

## In-Force ADRs Reviewed

- [0041 Connector packages](../../../adr/0041-connector-packages.md): a distribution found by the `fcon.connectors` entry point, a connection with a read side and a write side
- [0042 The change table](../../../adr/0042-the-change-table.md): the record of changes, created by the operator in the database written to, kept 30 days; followed as it stands
- [0046 Hosts run as pool users](../../../adr/0046-hosts-run-as-pool-users.md): two hosts are two users of the machine, so the file and what DuckDB leaves beside it must be open to both (design decision 3)
- [0008 fcon technical names](../../../adr/0008-fcon-technical-names.md): the package is `fcon-connector-duckdb`, the record of changes `fcon_change`

## New Durable ADRs Created

- [0058 DuckDB files opened per block](../../../adr/0058-duckdb-files-opened-per-block.md): DuckDB's own Python package, used by the connector package alone; a file opened only while a block is written or a read takes its rows out
