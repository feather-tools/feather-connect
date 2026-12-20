## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A scenario package index the scenario owns: a folder of wheels served over the simple API (PEP 691 JSON), which can be told to serve a library with different contents or to be unreachable, and which notes every file asked of it; the library "tidy-dates 2.1" as a pure wheel (pages/package_index.py) (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 1.2 Page objects for building "shop-flows 1.3" with or without its libraries, for `fcon publish` (with a token, cut off halfway, the same file again), for `fcon registry indexes | limits` and `fcon tokens add --publish`, and for what the registry and the audit log hold, read from the scenario's database (pages/package_publishing.py) (written and dry-run checked; runs in CI, which has Postgres 18)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 project-commands: the package file is built with its catalog and checksum; a failing check builds nothing (changed steps) (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.2 project-commands: a library with no ARM build is named; the libraries travel in the file (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.3 package-registry: a version and its library are kept; a library that doesn't match its hash is refused (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.4 package-registry: the team's own index serves the library, and the lock's own address is never asked (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.5 package-registry: a bundled file needs no index; without its libraries the file needs one (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.6 package-registry: a file for a newer flow library is refused, naming the check (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.7 package-registry: another file under the same number is refused; the same file again is already published (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.8 package-registry: a cut-off upload can be repeated; an unfinished upload is removed after a day (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.9 package-registry: the token's publish rate and the registry's quota (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.10 package-registry and server-commands: a viewer's token can't publish; the audit log names the publishing token; no reason in "production"; a publishing token is refused everything else (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.11 package-registry: an index's password shows only as set (written and dry-run checked; runs in CI, which has Postgres 18)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The migration (adds only): `stored_file`, `stored_file_chunk`, `package`, `published_version`, `package_library`, `published_version_library`, `package_index`, `registry_limit`; `api_token.scope`; the store's table descriptions
- [x] 3.2 The storage interface and its Postgres implementation: write a stream in chunks hashed as it goes, read a file as a stream and a member of a zip within a cap, remove a file
- [x] 3.3 The package file in `fcon_sdk`: the manifest's fields and reading it back; the lock read with `tomllib`, every library pinned with a hash and a Linux wheel for both processor families
- [x] 3.4 The publish service: the checks in order (size, checksum, description, contract, lock), the libraries fetched or taken from the file, the states, the version number never reused, the audit of every publish and refusal
- [x] 3.5 The index client: the simple API (JSON, else HTML), HTTPS only, no redirect to another index, a size cap and a timeout per file, the hash checked; the password sealed (ADR 0036)
- [x] 3.6 The limits: the size cap before reading, the quota under the tenant's lock, the rate counted from the token's publishes in the last hour
- [x] 3.7 The rights: `Action.PUBLISH` for an operator; the publish scope on tokens, refused every other action
- [x] 3.8 The API's publish route, streaming the body; `fcon publish`; `fcon build --bundle`; `fcon registry indexes | limits`; `fcon tokens add --publish`
- [x] 3.9 The sweeper job removing incomplete uploads older than a day, logged under `fcon.registry`

## 4. Completion

- [ ] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, pytest with 100% coverage, the dependency audit (all clean here but coverage and the audit, which need CI's Postgres 18 and network)
- [x] 4.2 Docs: `docs/architecture.md` (the registry), `docs/runbook.md` (an unreachable index, a full quota, the publish rate), `docs/requirements.md` § 7 (R2.1, R2.2, R2.11, R2.12, R2.14, R2.16; D-06 settled by ADR 0042), the README's build and publish lines
- [x] 4.3 The code review (AGENTS.md § Review guidelines), its findings triaged; an adversarial review proposed to the owner (security: code arriving from outside) (two rounds: round 1's three level 1 findings fixed, round 2 found none; level 2 left for one follow-up issue; level 3 in the PR body)
- [ ] 4.4 Run the full suite: every scenario passes, zero pending or undefined steps
- [ ] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos
