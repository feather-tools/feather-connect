## 1. First-time setup: `acceptance-tests/` exists; only what this change adds

- [x] 1.1 Page objects for the Packages pages, the Flows pages and the Workers page, on the server of the environment or scenario they show; a viewer and an operator signed in to an environment's dashboard

## 2. Step definitions: one task per group of pending steps; each fails for the right reason, then passes, then commit

- [x] 2.1 package-install: the page shows the version installed; an install waits for a worker; a refused version says what to do; a double click installs once
- [x] 2.2 package-switch: a viewer is refused; a failed switch shows its last error; a withdrawn version shows; a package's page lists its versions
- [x] 2.3 package-switch: the confirmation names the flows added and dropped; a version not ready says why and where to fix it; "production" needs a reason
- [x] 2.4 package-switch: a failed switch tried again, then cancelled; asking twice keeps the count; the second of two operators' switches is refused
- [x] 2.5 catalog-and-settings: a viewer is refused; a flow that has never run; switched on in the list, off on its page; a double click switches once
- [x] 2.6 catalog-and-settings: a new schedule, then the code's; a schedule in words refused; the second of two operators' schedules refused
- [x] 2.7 running-work: a running worker with what it hosts; a version no worker hosts

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 The rights: two actions, and each page and action refused below its role
- [x] 3.2 A switch, cancel and restart at the state row's version read; a switch to the version on its way left as it is
- [x] 3.3 The state's words and the unhosted version's words, shared by the command and the pages
- [x] 3.4 A package's versions, a page at a time, with a refusal's problem and fix
- [x] 3.5 The preview of a switch: flows added, dropped, renamed and staying; each problem with what fixes it
- [x] 3.6 A setting set and cleared at the version read; the value under an operator's
- [x] 3.7 The flows with their switch, schedule and last run; the migration's index
- [x] 3.8 The Packages pages: views, templates, routes, the install finished after the answer, the refresh
- [x] 3.9 The Flows pages: views, templates, routes
- [x] 3.10 The Workers page: view, template, route; isolation only for an operator
- [x] 3.11 The menu's three items, and the styles

## 4. Completion

- [x] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, pytest with 100% coverage, the dependency audit
- [x] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`, `docs/requirements.md` § 7 (R7.2, R7.7, R7.14)
- [x] 4.3 The independent verifier's checklist at 1280 px, and the code review of the actions, their findings triaged
- [x] 4.4 Run the full suite: every scenario passes, zero pending or undefined steps
- [x] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos
