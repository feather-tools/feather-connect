## Context

A connector is a `Source` or `Destination` subclass with a `settings` class and a `connection`
name (#49, #105). The catalog writer records each dataset's source and route's destination as
its class, its described attributes, its settings' JSON Schema and its connection. On the server
a connection is a name: its fields are the union of the schemas of the connectors that name it
(`fcon_server.connections.named`); an operator's values are rows per setting and sealed secrets
per name; a worker hands a read or delivery task the values its connector's schema names
(`connections.for_tasks`), and the host resolves them as the environment's layer. A connection
test runs the connector's `test` in a host, from the command line or a worker (#87).

This change builds issue 118's agreed design (owner, 18-Dec-2026), points 1 to 12, in one PR. ADR
0041 holds the choices that are hard to undo; this file holds the rest.

```mermaid
flowchart LR
    pkg["connector package<br/>fcon-connector-&lt;system&gt;<br/>(entry point fcon.connectors)"] -- "stream(name) / operation(name)" --> bound["bound Source / Destination<br/>+ binding: package, version, name, side"]
    flow["flow package<br/>(lock file pins the package)"] --> bound
    bound -- "fcon build / write_catalog" --> defs["definitions file<br/>+ connector_packages"]
    defs -- "fcon catalog record" --> cat[("catalog_definition<br/>connector_package_use")]
    cat --> list["fcon connectors list<br/>Connectors page"]
    cat --> named["connection fields<br/>read.* / write.*"]
    named -- "one side only" --> task["read / deliver task host"]
    named -- "both sides" --> check["self-check task host"]
```

## Goals / Non-Goals

**Goals:** the kit (package, stream, operation, capabilities, override points, self-check, sides),
binding by name, extension, entry-point discovery, versions in the catalog, sides on the server,
the self-check as the connection test, the listing (command and page).

**Non-Goals:** a real connector (#121 first); conformance levels (#28); budgets, OAuth, the
shared web client (#46, #88); installing packages into hosts (#64); templates (#125).

## Decisions

### 1. The kit is a package object of plain declarations in `fcon_sdk.kit`

`ConnectorPackage(name, system="Till", connection=<Settings class>, capabilities=Capabilities(...),
streams=[Stream(...)], operations=[Operation(...)], check=<function>)`; `name` is the
distribution's, and the package shows as "Connector for <system>". A `Stream` names its
`Source` class, key, change detection, optional shape, default options and the options a flow may
override; an `Operation` its `Destination` class, key, optional shape, defaults, overridable
options and an optional `check_write`, a function of `ctx` that tries a write that changes nothing
(kept by an operation built on it). `check` and `check_write` are refused at load when they are
not functions. `Capabilities` holds read modes, `repeat_safe`, `deletes` and call limits per minute
and per day. The package's version is its installed distribution's
(`importlib.metadata.version`), never written by hand. Rejected: decorators on classes (harder to
read the whole catalog at a glance; the package object is the one place a newcomer looks).

*Options* are the plain constructor keywords of a stream's or operation's class (a price list, a
page size): code-level, set by the package's defaults and, where allowed, by the flow.
*Settings* stay the connection's `Settings` class: what an operator sets per environment
(addresses, users, secrets). The two never mix, so an operator can't change what the flow's code
chose, and a flow can't hold a credential.

### 2. Binding gives today's `Source` and `Destination`, carrying a `binding`

`package.stream(name, connection=..., **options)` checks the options against the stream's
overridable ones (else `option-not-overridable`, listing the allowed), builds the class with the
defaults and options, and sets `connection`, `settings` (the package's connection class) and a
`binding` (package, version, kind, name, side, own or built on). `operation(...)` likewise; its
class is built with the operation's name first, as a `Destination` is built with its name, so a
route through it is named after the operation. A connector's `settings` is therefore an instance
attribute, no longer a `ClassVar`, and the catalog reads it from the instance. A
`Dataset` whose source has a binding takes the stream's key, change and shape when it gives none;
the rest of `Dataset` and `Route` is unchanged. Rejected: new `StreamDataset` and `OperationRoute`
types (two ways to declare one thing).

### 3. Extending: `package.own_stream(...)` and `package.own_operation(...)`

A flow's own `Stream` or `Operation` is bound with `package.own_stream(Stream(...), connection=...)`
on the package's connection and sides; to build on one, the flow subclasses the stream's class
and passes `Stream(..., based_on="invoices")`, which keeps the package's key, change and defaults
unless given. The catalog marks the binding as the flow's own, with what it is built on.

### 4. Sides: one settings class, two names on the server, one side per task

The catalog writes a bound connector's `settings_schema` as the package's connection class's,
and beside it, on the connector item, `"side": "read" | "write"`. The server names a sided
connection's fields `<side>.<name>`, secrets too (`read.api-key`), so the existing tables,
sealing (the place includes the name) and audit hold them unchanged. Every connector bound from a
package names its connection's fields on both sides, whatever side it uses itself (ADR 0041: a
package's connection has a read side and a write side), so an operator can set and test a side
no entry uses yet. A read or deliver task gets only its side's values, the prefix taken off, so
the host resolves them as today. In the host, the kit checks a side before the first call
(`fcon_sdk.kit.sides`): when no value of the side is given by an operator, the project or the
environment (no setting in a layer, no secret), the call fails as `read-not-configured` /
`write-not-configured`, naming the connection and the command that sets the side. Rejected: a
`side` column on the value tables (a migration that changes keys, for no gain over the name).

### 5. The self-check is the connection test of a package's connection

The test task of a sided connection is handed both sides' values (only the operator-started test
gets both), in a `check` frame of its own. The host finds the package by its recorded name among
the `fcon.connectors` entry points of the flow package's environment (only a distribution of that
name is loaded), and runs, each line on a thread within 15 s (the whole check within the
connection test's 60 s): the package's `check` once per set side (sign-in; not tried when the
package has none), the first block of each stream on the read side (then stops the read), and
each operation's optional `check_write` on the write side; a missing one is "not tried". A
stream or operation whose side is not configured is not configured; one whose side could not
sign in is not tried. Each line is OK, failed with its reason, not tried or not configured. The
server adds a warning line when every secret of the two sides has the same value. The outcome is
OK unless a line failed (its reason the first failed line's); the lines go in a new `lines`
column on `connection_test` (a JSON array of part, name, outcome and reason; optional).
`fcon connectors check` and `fcon connections test` are one code path; both print the lines
under the outcome, and `fcon connections show` prints the last test's. A connection that no
package makes tests as today.

### 6. The catalog records packages in use; the listing reads only the catalog

The definitions file gains `connector_packages`: one item per package the flow package binds
(name, version, display name, capabilities, streams, operations), written only when there is one,
so other packages' checksums don't change. `fcon catalog record` stores them in a new table
`fcon.connector_package_use` (tenant, package version, name, version, description), rows only
added. `fcon connectors list` and the Connectors page read the latest recorded version of each
flow package, the one its entries in the code point to, so a package that version no longer binds
is not listed; the server never imports code. One service reads them
(`fcon_server.catalog.connector_packages`), in the caller's tenant: a package in use at one version
by several flow packages is one line, two versions are two; beside each, the flow packages that
use it, the connections its bound streams and operations reach, and the flows whose dataset or
routes go through it, read from the latest definitions of the entries in the code. The words for
its parts ("read by changes since a time", "safe to repeat because it updates by key", "100 calls
a minute") are the service's, so the command and the pages say the same. Rejected: listing what is installed on the machine
running the command (it differs per machine and the server has none).

### 7. Folders and examples

`packages/connectors/*` and `packages/templates/*` join the uv workspace (`members`). The
scenarios use a generic till package written by the acceptance suite's scenario project, and the
inner tests a small one under `fcon_sdk`'s tests (convention 9). The import contract gains: the
product's packages never import a connector or template package.

### 8. The Connectors page (UI route)

A list of the packages in use (name as "Connector for <System>", version, streams, operations,
used by) and a page per package with its capabilities, streams and operations: the owner chose a
list plus a page per package, like the Connections pages, with the menu item "Connectors" after
"Connections" (the issue's UI checklist). A package's page is `/connectors/<package>/<version>`,
one per version in use, and adds its connections (linked to their pages), its limits, the flow
packages and flows that use it; a package not in use there is not found (404). With none in use,
the list says so and names `fcon connectors list`. Every signed-in role sees them (`SEE_SETTINGS`,
a viewer up, as the catalog's list); they change nothing.

## Threats (security-baseline)

- A read's host holding write credentials: the server hands one side only (decision 4); a test
  that asserts a read task's secrets are only the read side's.
- A self-check that writes: `check_write` must change nothing, stated in the kit's contract and
  checked by the till package's tests; the self-check never calls `write` (the host's test of a
  package whose `write_each` raises).
- Secrets in lines or logs: every line passes the task's redactor; log lines name the connection
  and line, never a value.
- Third-party package code: runs only in the package host, as flow code does; the server reads
  the catalog only.

## Risks / Trade-offs

- The PR is over the usual size (owner's choice); pushed at three points: the kit and catalog,
  the sides and self-check, the page.
- A package's options are code, not operator settings: an operator who needs to change one asks
  the developer. That's R13.15's split.

## Migration Plan

One migration that only adds: `fcon.connector_package_use`, and `connection_test.lines`
(optional). The previous version ignores both. Code that binds no package records as before.

## Open Questions

None. The page's layout was chosen by the owner on the issue (a list plus a page per package).
