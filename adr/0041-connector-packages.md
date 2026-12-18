# 0041. Connector packages: named streams and operations in their own distributions, found by entry point, with read and write sides

- Status: accepted
- Date: 2026-12-18
- Decision-makers: the project owner
- Decided in: issue #118 (`openspec/changes/connector-packages`)

## Context and Problem Statement

A connector is a `Source` or `Destination` class with settings (#49). A flow has to know its
insides to use it, so it can't ship ready to use, be changed in one place by a flow, or be
extended without a copy; and one connection's credentials serve reads and writes alike. The
first flows need built-in connectors for Postgres, Zakya and SAP S4 CPI, and a template package,
each versioned and released on its own (R13.13 to R13.20, the owner's decisions of 17 and
18-Dec-2026). The design of 17-Dec-2026 compared Airbyte, Meltano and Singer, Camel Kamelets,
Boomi, SAP CPI's externalized parameters and Hightouch, and settled on six layers: connector
kit, connector package, connection, stream or operation binding, flow, runtime settings.

## Considered Options

- A connector package is a Python distribution holding one package object (its connection's
  settings, capabilities, named streams and operations, self-check), found through the
  `fcon.connectors` entry point; binding a stream or operation gives today's `Source` or
  `Destination`, run in the package host like any flow code.
- A connector is a separate program spoken to over a protocol (Airbyte's and Singer's model),
  run in its own process or container.
- Connectors stay plain classes; a package is only a naming and documentation convention.
- Packages listed by module path in the flow project's `fcon.toml` instead of an entry point.

## Decision Outcome

Chosen option: "a Python distribution with one package object, found by entry point". It keeps
one language, one runtime (the package host, #66) and today's engine untouched: a bound stream
is a `Source`, a bound operation a `Destination`. The entry point is Python's standard way to
find plugins in what is installed, so someone else's package works with no change to the product
(R13.6), and the flow package's lock file pins each one at an exact version (R13.16).

A connection made by a package has a **read** side and a **write** side, each an instance of the
package's one connection settings class. The catalog marks each bound connector with its side;
the server keeps a side's values under the side's name (`read.api-key`) and hands a task only
its own side's values, so a read never receives write credentials (R13.20). Only the
self-check, which an operator starts, holds both sides, to sign each in and to warn when they
share credentials.

### Consequences

- Good, because a connector ships ready to use, and a flow names a stream or operation, sets
  only the settings the package allows, and can add or build on one in its own code.
- Good, because write credentials never reach a read's host, which is enforced on the server,
  not left to the connector.
- Good, because the engine, the ledger and the host protocol keep their shapes.
- Bad, because a connector runs inside the package host's Python, so it shares its libraries'
  versions with the flow's; a connector whose libraries clash needs its own flow package.
- Bad, because a package's code is trusted like the flow's: a third-party package runs with the
  flow's rights in its host (the host isolation of #66 applies to both).

## More Information

The protocol option was rejected: a second runtime and a wire format to keep, for isolation the
package host already gives. The convention option gives no listing, self-check or version per
route. The `fcon.toml` option makes each project repeat what installing a package already says.
