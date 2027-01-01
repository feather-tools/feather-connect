## Context

The owner decided every item point by point: #209 candidates 4 and 5 (29-Dec-2026), and the project
file's settings (1-Jan-2027, "remove the settings"). This change builds them; its own choices are below.

```mermaid
flowchart LR
  host["Package host<br/>(flow code)"] -- "block + labels of its new slices" --> sup["Supervisor<br/>(worker)"]
  sup -- "records, fingerprint less the excluded fields" --> read["Read<br/>(store)"]
  read -- "slice row, its labels" --> db[("Postgres")]
  cli["fcon holds --from"] -- "GET /holds?from=" --> api["API"] -- "holds_page" --> db
```

## Decisions

### 1. The package host computes a slice's labels and sends them with the block

Only the package's process may run its code (R2.17), and a slice of values is known only once a record
names it. So the host runs `partition_labels(values)` for each slice a block's records fall in that it has
not labelled yet in this read, and sends `labels` in the block's header; the supervisor checks them and
the read writes them on the slice in the block's own transaction (`ensure_partition(..., labels=)`, which
already keeps the last labels shown). An event seal's read does the same. A label is text of at most 200
characters, for a field of the dataset's split; anything else fails the read lasting, saying so.
A slice the function gives no label is sent `{}`, so it drops a label it had, and so is every slice of a
split dataset without the function. A header's labels take at most an eighth of it, beside the deleted
and skipped keys; a block with more sends the rest first in empty blocks, as it does skipped keys, and
the read keeps those until the block's records meet their slices. A label holds no NUL, which Postgres
cannot store (Codex's review).

Rejected: labels at the plan task, which runs no package code and knows only the slices it plans; and a
separate "label these slices" request, a second round trip for what the block already carries.

### 2. The hub's fingerprint leaves out `fingerprint_exclude`, as the in-memory engine's does

The read's `Dataset` takes the list from the definition at the task's version and passes it to
`record_fingerprint`, the function the in-memory engine already uses. No migration: a record whose stored
fingerprint counted a field now excluded shows as changed once, on the first read after the switch.

### 3. The kit's public modules re-export the internal code

`fcon_sdk.kit.web`, `kit.exact_json`, `kit.signing_in` and `kit.frames` import the names connectors use
and list them in `__all__`; the code stays where it is, one implementation. The promise of stability and
the import rule are ADR 0067's. The rule is a workspace test over the `src` of every package under
`packages/connectors/` and `packages/templates/`; the ready-made integrations' repository takes a copy
of the same test. A connector's tests may still use the flow library's test kit and its in-memory engine.

Rejected: moving the code into `kit`, which would make the host and the server import the kit;
and a finding of `fcon check`, which checks flow projects, not connector packages.

### 4. A failed command's JSON keeps its form and adds `error`

A command answering in the report form (project and server commands) keeps `schema`, `command`, `ok`,
`exit_code` and `findings`, and adds `"error": {"what": ..., "do": ...}` when it was used wrongly; the
operator commands that print their own JSON (`fcon workers`, `readiness`, `fcon data deliveries`,
`set-aside`, `waiting`, `follow`) print `{"error": {...}}` on standard output instead of text on
standard error. `do` is one string, the problem's lines of what to do joined by line breaks. Lists are
named fields: `{"holds": [...], "next": ...}`, `{"set_aside": [...]}`, `{"waiting": [...]}`.

Rejected: a second, error-only form for the report commands, which would make a program read two forms
of one command.

### 5. `fcon holds` reads the dashboard's pages

The API's `GET /holds` takes `from` and answers `{"holds": [...], "next": <key or null>}`, read by the
dashboard's `holds_page`, which pages by key already (waiting oldest first, then decided newest first).
`fcon holds approve` and `reject` read the one hold they decide by its id rather than the whole list.

### 6. The settings' "project" layer goes from the flow library

A hub sends only the environment's values, so the layer carried only `fcon.toml`'s. `Settings.resolve`
takes the environment's values and the code's; the in-memory engine's test values are given as the
environment's, which is what a test stands in for.

## Threats

- **A package's code sends labels** to fill the store or the pages: a label is text of at most 200
  characters for a field of the split, masked of the task's secrets, else the read fails; templates escape
  it (`test_session_labels.py`, `test_reading_labels.py`).
- **A program asks for another tenant's holds** with a key it made up: the page's tenant is the token's,
  a key that does not read back starts the list (`test_api_holds.py`).
- **An error answer leaks a secret**: the JSON error is the error helper's text, which never holds a
  password (convention 2); the report masks what it hides already.

## Risks / Trade-offs

- Removing options breaks flows that set them: `fcon check` names each (an unknown argument fails the
  import). The product is not in use yet (the owner, 29-Dec-2026).
- A label function that is slow runs once per new slice in a read, not per record.

Undoing it: revert the PR. No migration.
