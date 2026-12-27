## Context

The services behind these pages exist: deliveries and set-aside records (`fcon_server.delivery`),
stored versions (`fcon_server.data`), users and tokens (`fcon_server.users`), the registry's
settings (`fcon_server.registry`), readiness (`fcon_server.events`) and budgets
(`fcon_server.budgets`). The command line calls them; it lists whole, and
its changes to users, set-aside records and the registry take no row version. The pages of #173 set how a
page with forms works here: server-rendered, a form per action, a redirect after one that worked,
the page with the refusal's words after one that did not. The user left the design of the screens to
the builder on 24-Dec-2026; the mockups and the choices behind them are with the issues' comments.
The owner accepted every choice in those comments, and ADR 0050, on 25-Dec-2026, and asked for one
more: an administrator resets a lost password (decision 14).

```mermaid
flowchart LR
  p["Browser: viewer, operator,<br/>administrator"] --> rp["route pages"] & hp & dp["data pages"] & ap["administration pages"] & op["overview pages"]
  rp --> del["delivery: the lists,<br/>sending again, dismissing"]
  rp --> cat["catalog: operator settings"]
  hp["hold pages"] --> hold["delivery: holds, deciding"]
  dp --> data["data: slices, versions,<br/>comparing, following"]
  dp --> cat
  ap --> usr["users: people, tokens, audit log"]
  ap --> reg["registry: indexes, limits"]
  op --> dash["dashboard: picture, counts, search"]
  op --> ev["events: periods"]
  op --> bud["budgets"]
  del & hold & cat & data & usr & reg & dash & ev & bud --> pg[("Postgres")]
```

## Goals / Non-Goals

Goals: every page the four issues name; every action through a service with the one rights check;
no action done twice; no list or block read without a limit; no personal value or secret on a page.

Non-goals: unmasking personal fields (R10.5); acting on a delivery beyond its set-aside records and
a Retry of a failed one, on its own page (a deliver task belongs to no run, so no run's page has it);
the menu by role (#114); what #168 changes about switching off and on.

## Decisions

### 1. Four actions join the one rights table

`SEE_DELIVERIES` and `ACT_ON_SET_ASIDE` need an operator, `SEE_STORED_DATA` a viewer (R7.16),
`SEE_AUDIT_LOG` an administrator. The other pages use the actions that exist. A page shows a link
only where the caller may open it, except in the plain menu, as in #173. The lists the pages read
are services with the caller; the functions the commands call inside a transaction stay under them.

A viewer sees a route's totals (the picture, the record counts) and, for one record, each route's
outcome. The deliveries, and a destination's reason, which is its own free text and may name a
person, are an operator's.

Rejected: the rights a page checks written in the page (convention: one check, in the service); a
viewer refused every value on the Data pages (R7.16 gives them the data, masked).

### 2. A dataset's personal fields are masked by the service, for everyone

A record leaves `fcon_server.data` for a page with each `personal` field, and the person key,
replaced by `****`, a slice's name included when it is split by such a field, and a field that
changed says only that it did. Nothing can ask for the plain value yet. A field is masked when any
recorded definition of the dataset named it personal, since old versions still hold it; definitions
are kept unchanged. A dataset with none readable masks every field but the key. What a route sent or
would send (a delivery's changes, a hold) is made by its transform, which may have renamed a
personal field, so none of its values shows without the right to see personal data (decision 10),
nor the personal part of its slice's name: keys, kinds, reasons and counts do.

Rejected: masking in the template (the next page forgets it); the grant that shows them (R10.5
records each look; it is #83's); masking the payload by field name.

### 3. Two versions are compared from what each version kept

A version keeps its changes, not the whole slice. The keys changed by any version after the first
and up to the second are gathered in key order, 25 a page, and each is read as it was at both; a key
that ends as it began is left out. "Compared with nothing" (from 0) is allowed. The versions between
two compared are at most 200, and their changes at most 20,000; past that the page says to choose
nearer ones.

A version whose records are no longer kept (ADR 0039) can't be compared; the page says so, and the
versions listed say which.

Rejected: rebuilding both whole slices (a slice may hold millions of records); a stored comparison
(a write for a look, and a second truth).

### 4. A record's history is read backwards, a bounded number of versions at a time

The record's row says which slice it is in and which version changed it last. The history looks
through the slice's versions from there, 50 a page and at most 400 stored blocks. When a version
that changed the record took records from other slices, those are looked through too, under the same
limit: a version keeps which slices its moved records came from, not which record came from which.
The page offers to look further back, and stops where versions are no longer kept.

Rejected: an index of every record's versions (a row more per change, for ever, for a page rarely
opened).

### 5. A token's last use is written at most once an hour

`api_token.last_used_at` is written through the store as every change is, when the one it has is
older than an hour, so the audit log gains at most a record an hour for a token. The audit page
leaves out records that change only that, or a session's last use.

Rejected: a write per call; a write without an audit record (an exception to convention 14, which
is the owner's to give); reading it from the logs (they rotate).

### 6. A record count is by when the data was read or the delivery made

New, changed and deleted records come from the versions read in the period; unchanged ones from the
read tasks that ended in it, since a read that finds nothing new keeps no version. What a route
applied, found already current, refused or replaced is from the deliveries made in the period, as
they stand now; how many of the refused are still set aside, and what waits, is counted from the open
set-aside and waiting records of those deliveries. Totals are per flow, dataset and route. Days are
in UTC, as every time on the pages. So yesterday's numbers belong to each other, and a delivery that failed yesterday and went
through today counts as applied yesterday. The page says so.

Rejected: by when each ended (what was read yesterday would be missing from what was sent
yesterday); a table of counts kept up as work ends (a write more for each, and a second truth).

### 7. A pause on the page always ends

An operator picks how long: 1 hour, 4 hours, 1 day or 7 days; or types a time in the setting. Resume
sets the pause to none, over one the code sets.

Rejected: a pause without an end (nothing waits forever); Resume as a cleared setting (the code's
pause would come back).

### 8. Every change is made at the row version its page read

Sending again, dismissing, a user's role or state, and the registry's limits take the row version
read, as #173's changes do; the commands pass none and act on what they find. A second press for
what is already so writes nothing: a record already being sent again, a user already disabled. A
record set aside as it was read has no route, so it can only be dismissed.

Rejected: relying on each state's own check (it refuses the second press as an error, and lets a
role another administrator just changed be changed back unseen).

### 9. The picture is laid out and drawn on the server

`dashboard/picture.py` places the boxes in five columns and the template writes the SVG, each box a
link, coloured by the stylesheet. A table of the same links stands under it for a reader who cannot
use a picture. More than 200 boxes are not drawn: the page asks to pick a flow.

Rejected: a drawing library in the browser (a Node toolchain, ADR 0003); HTML boxes without lines.

### 10. A person can be given the right to see personal data

An approver without it sees keys, reasons and counts (#171, point 20). A token could have the right,
but nothing gave a person theirs (`fcon.user.is_personal_data_reader`, false for all), so nobody could
see what they approve, on a page or with a token, which acts with both. An administrator gives and
takes it, and the approver grant, on the Users page and with `fcon users`, audited. Deciding a hold
needs both an operator's role or above and the approver grant: the owner, 25-Dec-2026, correcting
#188's "whatever their role". The pages' caller
carries both. The Data pages stay masked for all (decision 2).

Rejected: every approver sees values (the owner decided otherwise in #171); values hidden from all
until #83 (no one could check what they approve).

### 11. A hold is grouped and ordered from what it keeps, up to a limit

The page groups by reason, by the route's group field, or by record; a hold is of one slice, so by
slice is the list's own row. Where each group waits under a hold of its own, the list, the title and
`fcon holds` name the group, or only number it for one without the right to see personal data. Groups by reason are counted in the database. Groups by a field, and
the biggest change first, need the kept changes themselves: they are read for a hold of up to 5,000
changes; a bigger one shows its changes as kept, 200 a page, and says so. The biggest change is the
one whose named field moved by the largest share. An approver without the right to see personal data
gets the changes in the order they are kept, since the biggest first would tell them how big. A group
is named in an address, a form and a command by one of its changes, never by its value, nor by the
digest the gate uses: a value of few possible ones can be found from its digest.

Rejected: the order kept as a column (a migration and a write per change for every hold, to sort a
page); grouping one page at a time (a group's count and its Approve would cover less than they say).

### 12. A decision goes by a page that says what it will do

Approve and Reject lead to a confirmation: how many changes of each kind go where, exactly as shown,
the hold's totals, and the reason where one is needed. It posts the part by its names (a rule, a
group's change, the keys of a page at most), the hold's row version, and which kinds it decides. A
part with deletes among other changes is never approved in one press: the page offers the others,
and the deletes on their own; the service refuses a mixed part that doesn't say it decides both. A
delivery held as one is decided whole, so its deletes have a box of their own to tick. The version
makes a second press, and one from a page read before another decision, change nothing.

Rejected: a dialog (needs scripts); re-reading the selection from the session (another tab changes
it).

### 13. What a rule would have held is worked out from what was sent

For each rule and the mass-delete limits, as typed and before saving, the last 7 days' answered
changes of the route are judged by the gate's own functions, each record against the one sent before
it, and each rule counted alone, whatever the route's mode: in `never` and `watch` the page says these
are what the rules would match. All are judged in one look over the changes. At most 20,000 changes are read, newest
deliveries first, and the page says how many. The flow's own precondition runs only in its package's
code, so its number is the count kept as deliveries were judged, or "not known". A rule about a field
that no change read sends says so.

Rejected: running the package's code for a preview (a host start for a look); only the counts kept
under the rules in force (says nothing of a value not saved yet, which is what #171 asks).

### 14. An administrator resets a lost password

The owner, 25-Dec-2026. `users.managing.reset_password` gives the person a password the administrator
types twice, as for a new user: it works for one sign-in (`must_choose_password`), then they choose
their own. Every session of theirs ends in the same transaction; their API tokens are left as they
are, since a token is its own secret. The store writes the audit record, whose password hash is a
secret column, so the record says the hash changed and never holds it. The Users page has a
"Password" form at the user's row version; `fcon users reset-password <name>` does the same on the
server's machine as `system:cli`, which is how an administrator with no other administrator gets back
in, as the first one is made there.

Rejected: a reset link sent by email (no mail is sent yet, #127); a reset that also revokes the
person's tokens (the owner kept them); a random password shown once (the administrator then has to
pass on a password they did not choose, and a typed one works the same).

## Threats (security-baseline)

- Someone below the role opens or posts to a page: each service requires its right, and a refusal is
  audited (tests: every page and action one role below).
- A personal value reaches a viewer: masked in the service, in a comparison, a record's page and the
  search (tests: each with a personal field, its value nowhere in the page).
- A personal value reaches the audit page: a slice's record there hides its values, its times and its
  read position when its dataset names any field personal (adversarial review, round 2; test).
- A split value reaches the Readiness page: a slice's value, so it shows as `****`, in what a period
  waits for too, when a dataset the flow waits for names any field personal; a period's audit record
  never shows it (adversarial review, round 3; tests).
- Someone without the approver grant opens or decides a hold: refused and audited in the service
  (tests: each page and action, an administrator without the grant included).
- A value reaches an approver without the right to see personal data: in a line, a title, a group's
  name, a reason, an address (tests: each).
- An operator without that right finds a value by trying one limit after another: on a route whose
  dataset names personal fields they get no count of a rule with a limit (`above`, `below`, `moves
  over`), tried or in force. A transform may have renamed the field, so none is told apart. Rules
  without a limit and the mass-delete limits keep their counts (test).
- A form names a key or a group that is not in the hold: refused, nothing decided (test).
- Another tenant's route, delivery, hold, record, user, token or audit record is named in an address:
  every query carries the request's tenant; 404 (tests: each).
- A secret is shown or kept: a new token is in the one answer to its form, which no browser stores;
  a password is never put back in a form; an index's address holding credentials is refused without
  being repeated; the audit page shows what the audit log kept, where secrets never are (tests).
- A destination's reason names a person: shown to an operator only (test).
- An administrator locks everyone out: the last administrator can't be disabled or lowered (the
  service's rule, shown on the page).
- A reset password is kept or reused: it works for one sign-in, is never put back in the form or
  printed, the audit record holds no hash of it, and the reset ends every session at once, so
  someone signed in with the lost one is out (tests).
- A token used at a high rate fills the audit log: at most one record an hour.
- A page is made to read without end: lists are 25 a page, stored blocks and versions looked through
  are capped, a search takes 200 characters at most, and a setting's value 300, refused before a rule
  is read out of it (tests).
- Names, keys and reasons hold HTML: templates escape everything, the SVG included (tests).
- Another site posts a form: the gate checks the form token and the Origin for every POST.

## Risks / Trade-offs

- A delivery that hits a passing error fails only after its tries, so the groups are by the last
  attempt's error.
- An administrator who types a first password knows it until the person signs in: the command's rule.
- Record counts over a day read that day's versions and deliveries, by index, on every look.
- The Routes page counts open work for the 25 routes it lists.
- Until #114, a viewer sees Routes and Administration in the menu and is refused, as with Flows.

## Migration Plan

One migration that adds a nullable column and indexes. The previous release ignores them.

## Open Questions

None. The owner accepted the choices in the issues' comments on 25-Dec-2026.
