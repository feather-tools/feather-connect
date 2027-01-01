# Getting started

You write a first flow, test it on your machine, try it on a hub of your own, and then put it on a
server. The flow sends a shop's paid orders to a warehouse. Both are kept in memory, so there is no
other system to set up.

## What you need

- [uv](https://docs.astral.sh/uv/), which also installs Python 3.14.
- Git, and Docker for your own hub.
- A checkout of Feather Connect, which your hub is built from:

```sh
git clone -c core.symlinks=true https://github.com/feather-tools/feather-connect.git
```

The `fcon` command runs from the checkout. Name it once in each new terminal, with your checkout's path:

```sh
# Linux and macOS
fcon() { uv run --project /path/to/feather-connect fcon "$@"; }
```

```powershell
# PowerShell
function fcon { uv run --project D:\path\to\feather-connect fcon @args }
```

## 1. Start a project

In an empty folder:

```sh
fcon new flow orders-sync --package shop-flows
```

It makes the project `shop-flows`, with the flow in `src/shop_flows/orders_sync.py` and its tests in
`tests/test_orders_sync.py`. Both work as they are, and both are yours to change.

## 2. Write the flow

Replace `src/shop_flows/orders_sync.py` with this flow:

```python title="src/shop_flows/orders_sync.py"
--8<-- "docs/examples/first_flow.py"
```

- The **dataset** `orders` is what the flow reads: where from, and the field that names a record.
- The **route** `warehouse` is where it goes.
- The function under `@to_warehouse.transform` shapes what this route sends. `fc.Skip` leaves a
  record out, and never deletes anything at the destination.

## 3. Test it

Replace `tests/test_orders_sync.py` with these tests:

```python title="tests/test_orders_sync.py"
--8<-- "docs/examples/first_flow_test.py"
```

Then check the project, and run its tests:

```sh
fcon check
fcon test
```

Neither needs a server. The second test shows what the hub does on every run: it remembers what it
read, so a later run sends only what changed.

## 4. Try it on your own hub

A flow runs only through a hub, yours included, so a trial finds what production would. Set yours up
once: [Your own hub](../../project-commands.md#your-own-hub) has the steps. Then, in your project, copy
`.env.example` to `.env`, put your hub's token after `FCON_ENV_DEV_TOKEN=`, and run:

```sh
fcon dev orders-sync
```

It builds the project, puts it on your hub, runs the flow once, and prints what it read and what the
route received. Your hub's dashboard, at <http://127.0.0.1:8088>, shows the run, each record and each
delivery.

!!! note "Before the first release"
    A new project takes Feather Connect's packages from
    [its package index](https://feather-tools.github.io/feather-connect/simple/). The index has
    nothing until the first release is published, so until then serve them from your checkout:
    [Before the first release](../../project-commands.md#before-the-first-release) has the two steps.
    `fcon check` and `fcon test` work without it, as they use the checkout's.

## 5. Put it on a server

With a server running ([Deploying Feather Connect](../../deploy.md)) and a token of it in your `.env`
([Naming an environment](../../server-commands.md#naming-an-environment)):

```sh
fcon build
fcon publish dist/shop-flows-0.1.0.fcon --env staging
fcon install shop-flows 0.1.0 --env staging
fcon switch shop-flows 0.1.0 --env staging
```

`build` writes the package file. `publish` has the server keep it, with every library it needs.
`install` has a worker load its code, and from the `switch` on, this version is the one that runs.

A new flow starts switched off. Switch it on under **Flows** on the server's dashboard.

## Where next

- Read from and write to real systems: the connectors for
  [Postgres](../../../packages/connectors/fcon-connector-postgres/README.md),
  [JSON web APIs](../../../packages/connectors/fcon-connector-http/README.md) and
  [DuckDB](../../../packages/connectors/fcon-connector-duckdb/README.md).
- Start from a complete project: the templates, such as
  [Currency rates](../../../packages/templates/fcon-template-currency-rates/README.md), which runs on live
  data, or [Table to warehouse](../../../packages/templates/fcon-template-table-to-warehouse/README.md).
- Write a connector of your own, and test a flow's harder cases:
  [the flow library](../../../packages/fcon-sdk/README.md).
