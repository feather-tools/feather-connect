# AGENTS.md

- For OpenSpec propose/apply/verify/archive workflows, use the `change-modes` skill: one worktree,
  branch and PR per change, from proposal to archive. It overrides the two-PR flow of the
  upstream `openspec-git-discipline` skill.
- Work starts from a GitHub issue and goes one issue at a time per worker; the manager session
  stays on `main`. See the `issue-workflow` skill (issue body, red/yellow/green rating, blocked by,
  task sessions and worktrees, the UI route).
- Code is written to the `maintainable-code` skill: as simple as the tests allow, readable by a
  person new to it, and every file and every function says what it is for.
- A change is done when the `change-modes` skill's § Definition of Done holds. A change that
  touches sign-in, permissions, data or input follows the `security-baseline` skill.
- Who decides what is in the `change-modes` skill, § Who decides. A product question the agreed
  design does not answer goes to the owner as a comment on the issue, never decided in code.

## Review guidelines

These apply to every review of a change: local reviews before a PR, and PR reviews (Codex's
GitHub reviewer reads this section).

**Stance.** The product evolves fast. Getting the functionality to fit the need matters more than
perfect code. Do not add code, or follow-up issues, for things unlikely to happen.

**Code a newcomer can't follow is a finding.** Every review asks whether a developer new to the
file would understand what it is for and why in a minute (the `maintainable-code` skill); a no
is level 2.

**Rules are checked by machines where they can be.** Each convention in § Project names the
check that enforces it (an import contract, a schema test, a scan in CI) or says it is checked
by review only. A review spends its time on what no check can see.

**Who reviews locally.** Codex, if it is available (`codex review --base main`); otherwise a
review by a different Claude model than the one that wrote the code.

**UI changes take the UI route** (the `issue-workflow` skill): mockups, a numbered checklist in
the issue, then an independent verifier against the real UI, before the owner sees code. A code
review covers only what a person can't see when testing: security, permissions, data, server
logic. No review for docs, cosmetic changes or very minor fixes.

**Adversarial review only with the human's consent.** When the agent judges the work complex or
critical — security, permissions, data — it proposes an adversarial review (or the
`adversarial-authoring` skill for a planning artifact) in one line, with the reason, and runs it
only if the human says yes. It is never mandatory.

**At most 3 review rounds.** After the third, stop and propose the next step to the human instead
of starting a fourth.

**Triage every finding before presenting it:**

1. **Breaks core functionality** — wrong results, data loss, a security hole → fix now.
2. **Plausible in real use, limited impact** → fix it if cheap; otherwise file **one** issue for
   all such findings, not one per finding.
3. **Rare or theoretical edge case** → one line in the PR body under "Deliberately not handled".
   No code, no issue.

Present the findings grouped by these three levels. In a PR review, report level 3 findings as
level 3, not as requests for changes.

## Project

Feather Connect is an open-source (MIT) integration hub: flows written in Python move data from
one source to many destinations, and developers, operators and AI agents run, monitor and repair
them from one dashboard.

**Stack** (owner, 21-Nov-2026; the reasons are in [`adr/`](adr/)):

- Python 3.14 only, for development and for the deployed server, managed with uv: a workspace of
  three packages (`packages/fcon-sdk`, `fcon-server`, `fcon-cli`), one lock file.
- Pages are rendered on the server as HTML: FastAPI and Jinja2 under Uvicorn, one process per
  container. HTMX comes with the first page that refreshes part of itself.
- Postgres 18 and later is the only database. For development, one shared Docker container
  (`docker compose up -d`, on `127.0.0.1:5442`) holds a database per worktree.
- The product has no Node toolchain. Node is on a developer's machine only for the OpenSpec CLI.
- One container image, `fcon`, for every role, from the root `Dockerfile`. Production on one
  machine runs `deploy/compose.yaml`: the upgrade step, the server and Caddy, with Postgres
  outside; the guide is `docs/deploy.md` (ADR 0015).

**Front end** (owner, 13-Nov-2026):

- Screens are laptops, desktops and larger monitors (owner, 19-Dec-2026): pages are built and
  checked at 1280 px and wider. No work goes into phone, tablet or other narrow widths, and a
  review raises nothing about them, until R7.22 (MX) is brought forward.
- Pages are server-rendered first. A part of a page is refreshed through HTMX attributes.
  Hand-written JavaScript is kept to what a browser test pins down; the rules are in the
  `test-driven-development` skill, `references/python.md` § JavaScript in a server-rendered page.
- React comes in only when a screen needs interaction that a browser test cannot pin down
  cheaply: branching logic in the browser, state kept across interactions, data reshaped there.
  Then React is added for that screen alone, mounted inside a server-rendered page; the
  dashboard is not converted.
- Adding it is an OpenSpec change with an ADR, because it brings a Node toolchain into the
  product. From then on the client's code follows the JavaScript column of the
  `outside-in-tdd` skill's § Reconcile and the server's the Python column; the acceptance suite
  stays `stack: python` and gets a second service in `support/stack.py`; and the promise that
  pages work with JavaScript off is withdrawn for that screen by a MODIFIED requirement.
- To keep that step cheap: what a page shows is computed in Python functions the template only
  prints; the services behind the pages are separate from the HTML routes, so a JSON route can
  call the same service; and everything the acceptance suite knows about the UI stays inside
  page objects.

**Tooling defaults, never asked**, added to those of the `change-modes` skill (§ Defaults): ruff to lint and
format (the defaults plus `S`, `B`, `I`, `UP` and the checks of convention 17), pyright in strict
mode, vulture, deptry, pytest for inner tests with 100% coverage, behave with Playwright for the acceptance suite
(`stack: python`), `uv run` for every command. The end-of-change checks are the Python column of
the table in the `outside-in-tdd` skill, § Reconcile, and CI runs them (`.github/workflows/`).
deptry reads one package's `pyproject.toml`: run it from each package's directory,
`uv run --directory packages/<package> deptry .`. Relaxed until the M1 release (#5): mutmut runs
weekly as a report, the Windows and macOS tests do not block, Dependabot proposes monthly.

**CI runs once, in the merge queue** (owner, 25-Dec-2026, #193). The comment at the top of
`.github/workflows/ci.yml` says the same:

- A pull request's own run has only the quick jobs, Checks and Specs. The full CI runs once, in
  the merge queue, on the PR combined with the latest `main`.
- A build never starts `gh workflow run ci.yml`; `workflow_dispatch` is only for debugging a CI
  problem by hand.
- Locally, run the tests of the files the change touches, plus the static checks (ruff, pyright,
  vulture, deptry, and the scripts' checks); acceptance runs only new or changed scenarios by name.
  The full Python suite never runs locally as a routine step.
- A session marks its PR ready when its local checks pass, and the manager queues it. If the queue
  fails, the session fixes the failing job and pushes, and the PR is queued again.

**Release checklist** (owner, 27-Dec-2026, #128; the load run 1-Jan-2027), in addition to the `change-modes` skill's
§ Releases: the restore drill has run since the last release, its timings recorded
(`docs/runbook.md`, The restore drill), and the hour's durability run has passed on the commit to
release, its report on the release's pull request (`docs/runbook.md`, How durable is it; #47). So has the load run,
with its report there too (`docs/runbook.md`, How fast is it; #283); releasing with a known miss is the owner's decision.

**Making a release** (owner, 28-Dec-2026, #235; ADR 0062). Only the owner tags.

1. In a pull request, `uv run scripts/release.py set-version 0.2.0rc1` for a trial, or `0.2.0`. The
   templates are released with the product (`RELEASED` in `scripts/release.py`); only the simulator
   keeps its own version: it is not released.
2. After its merge, the owner tags the merge commit on `main` and pushes the tag:
   `git tag v0.2.0rc1 && git push origin v0.2.0rc1`. "Publish a release" (`publish.yml`) does the rest.
   Started by hand on `main` instead, it is a dry run: it builds and tests, and publishes nothing.
3. A trial comes first when `publish.yml`, `pages.yml`, the Dockerfile or `scripts/release.py` changed
   since the last release. A project tries it by pinning `fcon-sdk`, `fcon-server` and `fcon-cli` to it.
4. When a run fails: after a passing fault, run its failed jobs again. A fault in the code or the
   workflow needs a new version, since a tag is never moved. When only "Package index" failed, the
   release is out: run "Pages site" (`pages.yml`) again.

**The documentation site** (owner, 28-Dec-2026, #233; ADR 0069) is made from the repository at each merge:
`docs/`, the packages' READMEs, and a reference taken from the code. Link to a file as GitHub follows it;
code in a page is a file in `docs/examples/` that a test runs. Checks builds it and stops at a broken link.
How to see it, and to add a page: [`docs/site/README.md`](docs/site/README.md).

**Conventions** (one line each; the reasons are in [`adr/`](adr/)):

1. Settings come only from `FCON_*` environment variables, and from `.env` in development.
2. Every command reports problems through the error helper in `fcon-cli`: what is wrong and
   what to do, never a password, never a traceback for an expected problem.
3. One logger: text on a terminal, one JSON object per line elsewhere.
4. Templates have no inline `<script>` and no `style=""`: the content policy refuses them.
5. Redirects are relative.
6. The flow library never imports the server or the command line.
7. Database calls are sync, through psycopg, with plain SQL in the store layer.
8. Tests that need a database are marked as such, and never skip.
9. Examples and names are generic: no real organisation, customer, vendor system or site. The
   exception is a ready-made connector package, its simulated system or template, which names the
   system it connects to or simulates under `docs/requirements.md` R13.17; it lives in
   fcon-ready-made-integrations, not here. Checked by review.
10. Technical names use `fcon`: the packages, imports, the command, `FCON_*` settings, and
    anything new such as the database schema, loggers, cookies and images. Text people read says
    Feather Connect.
11. Every table, call, token, session, log line, audit record and job carries the tenant; code
    takes it only from the request's or job's context, never from an address or a request body.
    The engine's claim, the sweeper's scans and the scan of what a changed key must seal again
    (ADR 0051) read across tenants; the row found gives its writes' tenant (ADR 0030).
12. Every table has `created_at` and `created_by`; a table whose rows change also has
    `updated_at`, `updated_by` and `row_version`. Times are `timestamptz` in UTC, from the clock
    object; SQL never calls `now()`, and leases and expiries several servers compare take the
    database's `statement_timestamp()` (ADR 0029). "By" is `user:<id>`, `token:<id>` or
    `system:<name>`. The store fills them from the context; no query sets them by hand, and no
    trigger does.
13. Concurrency: an edit applies only at the row version it read, else "changed by someone else"
    (409 in the API); work is claimed with `FOR UPDATE SKIP LOCKED` and an expiring lease; what
    must happen once is a unique constraint written with `ON CONFLICT DO NOTHING`; default
    isolation, short transactions, never one open across a call to another system, rows locked
    tenant then id.
14. Tables: in the schema `fcon`, always named in full, singular snake_case; `_id`, `_at`, `is_`;
    key `(tenant_id, id)` with ids from `new_id()`; a reference carries the tenant; every
    reference is indexed and every index starts with `tenant_id`; fixed sets are text with a
    `CHECK`, never an enum; `text`, not `varchar(n)`; text keys `collate pg_c_utf8`, lists for
    people sorted `collate "und-x-icu"` in the query only; no "deleted" flag; long lists paged by
    key, never `OFFSET`; rows written through the store's helpers, which write the audit record.
    The exceptions are the bulk data rows that sealing and compaction write set-based (record
    state, record and snapshot blocks): stamped through `tx.stamp()`, audited once per sealed
    version (ADR 0022); task log lines, written set-based by the worker, never audited (ADR
    0037); inbox events, written set-based when they are stored, never audited (ADR 0038; the
    owner, 18-Dec-2026); a registry's file chunks, written set-based, never audited, so the audit
    log never holds a file's contents (ADR 0045; the owner, 22-Dec-2026); budget window rows,
    counted in place by the budget service, never audited, while the limits stay audited (ADR
    0048; the owner, 23-Dec-2026); changes kept while they wait for approval, written and deleted
    set-based, never audited, so the audit log never holds a record, while the holds and waiting
    records stay audited (ADR 0049; the owner, 23-Dec-2026); secrets sealed again under a new key,
    which keep their row's version, time and "by", audited once per run (ADR 0051); and the engine's own
    moves, without an audit record, and its claim's index, not led by `tenant_id` (ADR 0030).
    Record state's last-changed version is a plain id, unindexed, so its updates stay HOT (ADR
    0020). Checked by review.
15. Migrations expand, then contract: a migration only adds (tables, columns that are optional or
    have a default); removing or renaming waits for a later release; a migration that ran is never
    edited. One exception, made once: the starting schema, which replaced the migrations from before the
    first release (ADR 0068). The code review checks every migration against this.
16. Flow and package code never reaches the store or gets the product's database address; only
    the server and the worker do.
17. Code follows the `maintainable-code` skill. Checked by ruff: every public file, class and
    function outside the tests has a description (`D`, Google style), complexity at
    most 10 (`C90`), few branches, statements and parameters (`PLR0912`, `PLR0915`, `PLR0913`),
    no commented-out code (`ERA`), no swallowed error (`BLE`). A kept finding carries
    `# noqa: <code>  # <reason>`. Private functions' and test files' descriptions, and whether a
    description is true, are checked by review only.
18. The change that closes an issue updates the Issues and Status of its requirements in
    `docs/requirements.md` § 7 in the same PR. Checked by review.
19. Nothing loops or waits forever: work that can't make progress (never fits a budget, keeps
    replaying, waits on what won't come) is detected, stopped with a lasting failure or a visible
    state, and tells the operator what is wrong and what to do (the owner, 23-Dec-2026). Checked
    by review: an endless case is level 1.
20. The newest version wins (Q-19): an older version of a record never overwrites a newer one,
    in the hub's data or at a destination, whichever trigger, retry, replay or force push brought it
    and however things run side by side (the owner, 25-Dec-2026). Checked by review and the fault
    tests: a way for an older version to win is level 1.
21. A delete is checked at the source first (R3.34): whatever found it, the source is asked for that
    record by its id, and only a clear "not there" makes it a delete, never an error or no answer
    (the owner, 25-Dec-2026; built by #206). Where the source can't be asked by id, an event that
    itself says the record was deleted is trusted, as the source's own word. A route's own `Delete()` is the flow's choice and needs
    no check. Checked by review: a new way to delete without the check is level 1.
22. A command that changes the product's data calls the server with a token; none reaches the
    database itself (the owner, 30-Dec-2026, #209; ADR 0064). The only exceptions are what must run
    where no server can answer yet or any more: `fcon server` and `fcon worker` themselves, the
    upgrade step (`fcon db upgrade`), making the first administrator and getting an administrator
    back in (`fcon users add`, `fcon users reset-password`), and sealing secrets again under a new
    key (`fcon secrets reseal`), which needs both keys of the server's machine. A developer's `fcon new`,
    `check`, `test` and `build` read only the project's files and are allowed. A flow runs only
    through a hub, a developer's own included (`fcon dev`; ADR 0065). Commands still to
    move are listed in ADR 0064. Checked by a test of fcon-cli that lists the command modules
    allowed to open the store: a new one fails it.

**Adversarial reviews** (owner, 6-Dec-2026). An adversarial review the owner agreed to runs up
to **5 rounds**, not 3: after each round's fixes, another round runs while the last one found
anything at level 1 or 2, and it stops at the first round that finds none. After the fifth, stop
and propose the next step to the owner. Ordinary reviews keep the limit of 3 in § Review
guidelines.

**Who decides** (owner, 23-Nov-2026; the full table is in [`docs/process.md`](docs/process.md)).
The owner decides scope, the agreed design, the proposal and specs, every ADR, and the merge. The
developer running a build approves its design and tasks. A product question the agreed design does
not answer goes to the owner as a comment on the issue, never decided in code, and its answer is
added to the issue's design.

**Worktrees.** The ports come from the issue number `n`: development `18000 + n`, acceptance
`19000 + n` (issue 4: 18004 and 19004); the main checkout keeps 8080 and 8030. Each worktree has
its own database `feather_issue_<n>` in the shared container. `uv run scripts/worktree_env.py <n>`
writes the worktree's `.env` (both ports, the database address, and a random `FCON_SECRET_KEY`
when it has none; other lines are kept) and creates the database; `--drop` removes it when the
worktree goes. Nobody can sign in to a new database: `uv run fcon users add admin` makes its
first user, an administrator, with the password typed (later users' passwords work once). The
acceptance suite makes its own users and keys.

**Windows.** Four things differ on a Windows machine:

- The skills under `.claude/skills/` are symbolic links. They work only with Developer Mode on
  and `git config core.symlinks true` set before the checkout; without both, each link is a
  one-line text file and its skill is missing from the session. If a skill named in this
  file or in `CLAUDE.md` is not in your skill list, read `.agents/skills/<name>/SKILL.md` and follow it.
- Tools installed with npm are called with `.cmd` in PowerShell (`openspec.cmd`) unless the
  user's execution policy allows scripts.
- mutmut does not run on Windows itself: run it in CI, WSL or a Linux container.
- Stopping `uv run` by its PID can leave its Python child holding the port: stop the whole tree,
  `taskkill /T /PID <pid>`.
