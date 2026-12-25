## Why

The dashboard shows runs, flows, packages, connections and workers. What happens to the data after
it is read, and who may do what, is still seen and changed only from the command line: a failed
delivery, a record the destination refused, the versions of a slice, a user's role, an API token,
the audit log. Nor does any page show how sources, datasets, routes and destinations hang together,
or how many records went through them. An operator, a viewer and an administrator should each do
their work on the pages alone (#174, #175, #176, #177). And since #172 unusual changes wait for a
person, who can look at them and decide only from the command line, and an operator can choose what
waits only there (#188).

## What Changes

- **Routes** (operator and above, #174). One row per route: dataset, destination, on, off or
  paused, what waits, is held, failed or is set aside, and its last delivery. A route's page lists
  its deliveries, newest first, with the failed ones grouped by error. An operator pauses it for a
  chosen time, resumes it, and switches it off or on.
- **Set-aside records** (operator and above, #174): send one again, or dismiss it with a reason.
- **A delivery's page** (operator and above, #174): its attempts, and what the destination answered
  for each record.
- **Holds** (approvers, #188). One row per hold, waiting first, oldest first, one waiting too long
  marked. A hold's page says in a sentence how many changes wait, where they go and how many others
  went; groups them by reason, by the route's group field or by record, the biggest change first;
  shows each as one line, opening to the source, what will be sent and the destination now. An
  approver approves or rejects a record, a selection, a group or the whole hold, after a
  confirmation that says exactly what will happen; deletes are confirmed on their own.
- **What waits** (operator and above, #188), on a route's page: the mode, the rules and their
  limits, each with its source, and beside each rule how many of the last 7 days' changes it would
  have held, before anything is saved.
- **What was sent** (operator and above, #188), on a delivery's page: the same view of its changes,
  read only, held or not.
- **Settings of a dataset and a route** (#174): every setting in force with its source, changed or
  cleared back to the code's as on a flow's page.
- **Data** (everyone signed in, #175). The datasets; a dataset's slices in business words; a
  slice's versions with what each added, changed and deleted; two versions compared; and one
  record followed by its key across versions and routes. Personal fields show as `****`, and a
  destination's own words only to an operator.
- **Administration** (administrator, #176). Users: add, change role, disable and enable, and reset a lost password (also `fcon users reset-password`; the owner, 25-Dec-2026). API tokens: make one, shown once; revoke. The audit log: who did what to which item
  and when, narrowed by person, action and item. The registry: its package indexes and its limits.
- **Overview** (everyone signed in, #177). A picture of the flows, each box a link; record counts
  over a chosen period; why a flow waits; the calls each budget has used; and a search box on
  every page for names and record keys.
- Three items in the menu's plain list, and tabs under them (#114 groups the menu by role).

Every action goes through the service the command line uses, so its right, its audit record and its
refusals are the same. Where the environment is protected, a change to a route, a dataset or a
set-aside record asks for a reason. A form carries the version its page read: a second press does
nothing more, and a change someone else made meanwhile is shown, not overwritten.

An administrator can give a person the right to see personal data, and to decide holds: without it an approver sees
each waiting change's key, reason and kind, not its values. A route's code may name the field that
titles a record and those that matter most. `fcon holds` can group and decide by group as the page
does.

An API token now keeps when it was last used, to the hour.

Not in this change: a new password for a user who forgot theirs; skipping, replaying, reversing or superseding a delivery on the pages; showing
a personal field on the Data pages to someone allowed to see it (R10.5); closing a period or setting a budget there;
approving by phone or email; alert emails (#127); a minimum policy for a whole environment;
what #168 adds to a route switched off; the menu by role (#114).

How we will know it is broken: each action already writes its audit record with the request id; the
pages add none of their own. Nothing new to watch, and no new alert.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `run-monitoring`: the flow picture, the record counts and the search.
- `deliveries`: the Routes pages, the set-aside records and a delivery's page.
- `approvals`: the Holds pages, choosing what waits, and what was sent.
- `catalog-and-settings`: a dataset's and a route's settings on their pages.
- `stored-data`: the Data pages.
- `events-and-readiness`: why a flow waits, on a page.
- `call-budgets`: what each budget has used, on a page.
- `users-and-access`: the Users, API tokens and Audit log pages.
- `package-registry`: the Registry page.

## Impact

- `fcon_server`: page modules with their views and templates; paged lists of routes, deliveries,
  set-aside records, slices, versions and audit records; a comparison of two versions and a
  record's history; a row version on a user's, a set-aside record's and the registry's changes; new rights to look or act; a person's
  right to see personal data; a hold's changes grouped, ordered and decided by group; what a rule
  would have held; when a token was last used.
- `fcon_sdk`: a route's `review`, the field that titles a record and those that matter most.
- `fcon_cli`: `fcon tokens` shows when a token was last used; `fcon holds` groups and decides by
  group; `fcon users` gives and takes the rights to decide holds and to see personal data.
- Data: one migration that only adds: one column and the indexes the lists read by.
- Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`,
  `docs/requirements.md` § 7 (R6.7, R7.2, R7.5 to R7.9, R7.16, R7.19, R7.23, R8.3, R9.2).
- Undoing it: the pages can go back out; the column and the indexes are unused then.
