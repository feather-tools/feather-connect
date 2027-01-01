## Why

The flow library still offers options the hub ignores, or never runs: a promise a developer writes into
a flow and the product doesn't keep. The owner went through them one by one on 29-Dec-2026 (issue 209,
candidates 4 and 5, build 4) with this rule: keep what is good and causes no problem, remove only what
promises something the server doesn't do. On 1-Jan-2027 the owner added the project file's
`[settings.*]` tables, which no hub reads since the local run went (#271): "remove the settings".

What people get: what a flow says is what the hub does; connector authors import from a public home the
product promises to keep; and a program reads every `--json` answer, errors included, the same way.

## What Changes

- **Built:** `fingerprint_exclude` on a dataset: fields that change on every read, such as a read time, no
  longer make a new version on the hub. `partition_labels`: the hub runs the flow's function and shows each
  slice by the labels it gives.
- **BREAKING, removed:** `Full(delete_cap=...)` (a route's approval rules and mass-delete limits do this),
  `Source.partitions()` (only the in-memory engine read it; automatic slices come back with #250),
  `Route(priority=...)` (the `call-priority` setting stays and orders work), a destination's `key_memory`,
  and a dataset's `transform_version` with the check's warning about it. The DuckDB and Postgres
  connectors no longer take `delete_cap`.
- **BREAKING, removed:** the `[settings.<name>]` tables of `fcon.toml`, the check's findings about them,
  the names `fcon check --env` sent with them, and the flow library's "project" layer of a setting's
  value. A connector's setting takes the operator's value on the hub, else the code's default. The
  skeleton's and the five templates' `fcon.toml` lose their example values; their guides set them on the hub.
- **Connector kit:** `fcon_sdk.kit` gains public modules for what connector authors import from internal
  ones today: web calls (`kit.web`), exact JSON (`kit.exact_json`), signing in (`kit.signing_in`) and the
  frame limits (`kit.frames`). They and the kit are promised stable between versions; `fcon_sdk.boundary`,
  `core` and `engine` stay internal. The three built-in connectors switch, and an import rule refuses a
  connector or template package whose code imports the internal modules (ADR 0067).
- **BREAKING for programs:** every `--json` answer is one JSON object, with its data in named fields;
  a command that fails answers `{"error": {"what": ..., "do": ...}}` beside them. `fcon holds --json`,
  `fcon data set-aside` and `waiting` gave a bare list, `fcon data follow` printed several lines; an
  operator command's error went to standard error as text.
- **`fcon holds` is paged**, as the dashboard's Holds page is: waiting holds first, oldest first, then
  decided ones, 25 at a time, with a `next` marker (by key, convention 14); `--from` gives the next page.

How we will know it is broken: nothing new runs unattended. A label the code gives that the hub can't take
fails the read, saying what to change; a field left out of the fingerprint shows as "unchanged" in a
run's counts.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `flow-library`: a setting's value comes from the environment, else the code; a field that changes on
  every read makes no change; a slice is named by the label the code gives.
- `flow-testing`: deletes no longer wait for a share of the dataset; a route's mass-delete limit holds them.
- `route-transforms`: its scenarios no longer give a delete share.
- `project-commands`: no warning about a transform version; one JSON object for every answer, errors
  included.
- `server-commands`: a setting's value is the code's or the environment's; the holds a page at a time.

## Impact

- `packages/fcon-sdk`: declarations, catalog, change detection, settings, the in-memory engine, the
  package host (labels), the kit's new public modules.
- `packages/fcon-server`: the read's fingerprint and slice labels, the check API, the holds API.
- `packages/fcon-cli`: `fcon check` (settings tables, transform versions), every `--json` answer,
  `fcon holds`.
- The connectors, the five templates, the skeleton; docs (`project-commands.md`, `architecture.md`,
  the SDK's README, the connectors' READMEs); ADR 0067.
