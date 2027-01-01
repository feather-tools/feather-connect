# ADR Review Manifest

- Status: completed
- Review date: 2027-01-01

## Review Summary

One new decision, ADR 0067: the connector kit's public modules, promised stable, and an import rule that
refuses the flow library's internal modules in a connector's or a template's code. It amends ADR 0041; the
owner accepted it on 01-Jan-2027.

## In-Force ADRs Reviewed

- 0002 (three packages): the flow library still imports neither the server nor the command line.
- 0041 (connector packages): amended by 0067.
- 0063 (ready-made integrations in their own repository): its connectors follow 0067.
- 0027 (a project's files and answers): its one JSON form now covers every command, errors included;
  `fcon.toml` keeps `contract` only.
- 0065 (a flow runs only through a hub): its last use of the project's settings goes.
