## 1. First-time setup: `acceptance-tests/` exists; only what this change adds

- [x] 1.1 Page objects: the Packages page's form to publish; an install from before the developer role was retired

## 2. Step definitions: one task per group of pending steps; each fails for the right reason, then passes, then commit

- [x] 2.1 users-and-access: a developer is refused; Dee is an operator after the upgrade; two administrators change Ben's role
- [x] 2.2 server-commands: the tokens' roles, and the suite's own token, an operator's
- [x] 2.3 package-registry: a file published on the page, with scripts off, twice, no package, a viewer
- [x] 2.4 package-registry: installed right after publishing, and refused by the load check

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 The rights table with three roles; a role someone gives, and one the database keeps
- [x] 3.2 The migration: users and tokens, two tenants, no hash in a record, nothing to do on a new database
- [x] 3.3 `fcon users add`, `fcon users set-role` and `fcon tokens add` refuse the developer role; the Users and Tokens pages too
- [x] 3.4 The gate: a token read from an upload's start, and every way it is missing
- [x] 3.5 Publishing from a file: its package and version read, a file refused is audited and logged
- [x] 3.6 The route: the right first, the cap as bytes arrive, two at once, a stalled or cut-off upload, the temporary file gone
- [x] 3.7 The Packages page's form, and what the package's page says after a publish
- [x] 3.8 The standard setup's volume for uploads

## 4. Completion

- [x] 4.1 The static checks (ruff, pyright strict, vulture, deptry per package), and the tests of the files touched; the full suite runs in the merge queue
- [x] 4.2 Docs: `docs/server-commands.md`, `docs/deploy.md`, `docs/architecture.md`, `docs/runbook.md`, the SAP product feed project's README, `docs/requirements.md` § 7 (R7.7, R10.2)
- [x] 4.3 The independent verifier's checklist (#189, items 1 to 6) in a real browser at 1280 px; the code review, at most three rounds
- [x] 4.4 The new and changed scenarios pass, zero pending or undefined steps; their videos recorded
- [x] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos

At archive the delta merges the requirements only. Bring these up to date by hand in `openspec/specs/`:

- `users-and-access`, Purpose: "viewer, operator, developer or administrator"; there are three.
- `server-commands`, Purpose: a token's role is "viewer, operator or developer"; it is a viewer's or an operator's.
- `package-registry`, Purpose: publishing sends the file from the command line or the dashboard.
