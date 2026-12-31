## 1. Acceptance

- [ ] 1.1 The new and changed scenarios with their steps: a read time left out of a change (dev loop),
      stores shown by their labels (slice table), thirty holds on two pages, the error of a command used
      wrongly; the delete-share and transform-version scenarios gone

## 2. Removed from the flow library

- [ ] 2.1 `Full(delete_cap)`, `Source.partitions()`, `Route.priority`, `key_memory`, `transform_version`
      and the check's warning; the DuckDB and Postgres connectors' `delete_cap`
- [ ] 2.2 `[settings.<name>]` in `fcon.toml`: the check's reading and findings, the names `--env` sends,
      the server check's project values, the settings' "project" layer; the skeleton and the templates

## 3. Built

- [ ] 3.1 `fingerprint_exclude` on the hub's reads
- [ ] 3.2 `partition_labels`: the host's labels with each block, checked and written on the slice

## 4. The connector kit

- [ ] 4.1 `kit.web`, `kit.exact_json`, `kit.signing_in`, `kit.frames`; the connectors switch; the import rule

## 5. JSON and holds

- [ ] 5.1 One object for every `--json` answer, errors as `{"error": {"what", "do"}}`
- [ ] 5.2 `GET /holds?from=` and `fcon holds --from`, a page at a time

## 6. Completion

- [ ] 6.1 Docs, `docs/requirements.md` § 7, ADR 0067
- [ ] 6.2 The checks for the files touched
- [ ] 6.3 The code review; every finding triaged
- [ ] 6.4 The specs synced by hand and the change archived
