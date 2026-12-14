## Why

An operator can see and change a connection's settings and secrets today only with
`fcon connections` (#105). Issue 87 asks for the same on the dashboard, so an operator who works
in the browser does not need a terminal and the database's address: Configure → Connections, and
one page per connection (R8.5). This change builds those pages on #86's shell and #105's
service, so a change made on a page shows in the command and the other way round (R8.6).

What people get: a Connections page listing every connection the deployed code names, with what
uses it, how many of its settings and secrets are set, and its last test; a page per connection
with each setting's value in force and where it comes from (`code`, or `operator: user:<id>,
<when>`), each secret as Set or Not set with who and when; and, for an operator, Edit, Clear
(back to the code's value) and Set or Replace a secret, each with a reason, each audited, each
refused as "changed by someone else" when another operator saved first.

## What Changes

- **A Connections item in the plain sidebar**, and two pages: `/connections` and
  `/connections/<name>`. Seeing them needs the operator's right (`SEE_CONNECTIONS`), as the
  command does; a viewer is refused. Hiding the item by role waits for #108.
- **Forms on the connection's page**: Edit a setting, Clear an operator's value, Set or Replace a
  secret in a password field. Each form carries the version the page read and a reason; the
  answer is the page again, with what changed or why it was refused. #86's script keeps a form
  from being sent twice.
- **No secret's value leaves the server**: the pages read only whether a secret is set; the
  password field is never filled in.

Not in this change, waiting for the owner's answers on issue 87 (14-Dec-2026): Test connection on
the page (question 6: the server has no package code), and the actions run now, read again,
cancel and retry, and Approvals → Holds (questions 1 to 5). The menu by role and the dark theme
are #108.

How we will know it is broken: each change and refusal already writes one line on
`fcon.connections` and an audit record (#105); the pages add nothing new to watch.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `connections`: the Connections pages, as an operator sees and changes them in the browser.

## Impact

- New `fcon_server/connection_pages.py` (routes) and `connection_views.py` (what each page
  shows), two templates, the sidebar's third item, a few CSS rules.
- No migration, no new dependency, no new right.
- `docs/requirements.md` § 7: R8.5 and R8.6 (pages).
