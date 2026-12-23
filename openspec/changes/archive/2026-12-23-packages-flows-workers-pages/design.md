## Context

The services behind this change exist: installing and switching (`fcon_server.registry`, ADR
0045), operator settings (`fcon_server.catalog.operator_settings`, ADR 0019), the list of workers
(`fcon_server.worker.listing`). Only the command line and the API call them. The Connections pages
and the run actions (#87) set how a page with forms works here: server-rendered, a form per action,
a redirect after one that worked, the page itself with the refusal's text after one that did not.
The user approved the mockups and the choices behind them on 23-Dec-2026 ("Build it as drawn"); the
agreed screens are in issue #173's checklist.

```mermaid
flowchart LR
  op["Operator's browser"] --> pages["package_pages, flow_pages,<br/>worker_pages"]
  cli["fcon packages, switch,<br/>settings, workers"] --> api["the API and the commands"]
  pages --> reg["registry: installing, switching,<br/>package_versions, switch_preview"]
  api --> reg
  pages --> cat["catalog: operator_settings, flows"]
  api --> cat
  pages --> lst["worker.listing"]
  api --> lst
  reg --> pg[("Postgres")]
  cat --> pg
  lst --> pg
```

## Goals / Non-Goals

Goals: the three pages and the pages under them; every action through the service the command line
uses; no action done twice; no one's change overwritten unseen.

Non-goals: a new right to act; withdrawing, uninstalling or publishing on the pages; the menu by
role (#114); refreshing part of a page (HTMX).

## Decisions

### 1. The pages are an operator's through two actions of their own in the one rights table

`SEE_PACKAGE_VERSIONS` and `SEE_FLOWS` need an operator; the Packages and Flows pages require them.
The Workers page requires `SEE_OVERVIEW`, a viewer's, as the list of workers does. The actions
themselves keep their rights (`INSTALL_VERSIONS`, `SWITCH_VERSIONS`, `CHANGE_SETTINGS`).
`fcon packages` stays a viewer's.

Rejected: raising `SEE_PACKAGES` to an operator (it takes `fcon packages` from viewers, whose spec
promises it to anyone signed in); asking for the right to act in order to look (a page and an
action would then never differ, and #114's menu needs the page's own action).

### 2. A form names the row version its page read, and the services check it

`switch` and `cancel_switch` take the version of the package's state that was read, 0 before its
first switch (the page's Try again is a switch to the same version, which a failed switch takes; so
`restart_switch` takes none). It is the state row's version less its failed starts
(`switching.read_version_of`): a worker counting a failed start is no one's change, and refuses no
press. `set_setting` and `clear_setting` take the version of the operator's value, 0 when there has
never been one, and the kind of entry, a flow, so that a dataset's or a route's name posted by hand
is not found. Another version raises `ChangedBySomeoneElseError`, shown
as "changed by someone else since it was read" (409). The commands pass none and act on what they
find, as before. What was asked for already is no conflict and writes nothing: a switch to the
version already on its way, a setting set to the value it has, a cancel of a switch that is gone.
A cancel sends the switch's target too: when that version was switched on meanwhile, it is refused.

So a second press changes nothing, with scripts on or off. A switch asked for again no longer
starts its count of failed starts from 0, for the command line too; `--restart` does that.

Rejected: a one-time token per form (a second store of what the row version already says);
comparing only the versions' numbers (a switch cancelled and asked for again in between would pass).

### 3. The switch's confirmation is a page at an address, computed by the switch's own checks

`GET /packages/<package>/versions/<version>/switch` reads, without locks and without writing, the
flows of the switched-on version and of the target by their catalog entries, and runs the same
checks `switch` runs. An entry in both stays (renamed if its name differs), one only in the target
is added, one only in the switched-on version is dropped. Each problem carries what fixes it (a
connection, a flow or the package), which the page links to; the command line keeps its commands.
The press runs the checks again, on locked rows.

A connection's page shows the fields an installed version names too, before its switch
(`settable_connections`, which the changes already took): it is where a missing secret is set.

Rejected: confirming in the version's row (no room for the flows and the problems, and the page
refreshes itself during an install); a dialog (needs scripts).

### 4. An install is answered at once and finished in the background of the same request

The form's route queues the install and answers with a redirect; after the answer is sent, it waits
for the worker as the API's route does (`wait_for_install`, at most 45 seconds) and finishes the
install, for four installs at once at most. The sweeper finishes the others, and one whose server
stopped meanwhile or that took longer. The page refreshes itself every 5 seconds while an install or
a switch is in progress, by a `meta` refresh, as a connection's page does while it tests; not while
it answers a refusal or has a Reason field, which a refresh would take away, and not once the
install or the switch has ended (done, refused, failed or cancelled). The refresh's address carries
`refreshed=1`, and the gate does not count such a GET as use, so a page left open is still signed
out for idleness (the owner, 23-Dec-2026; a security control). While no worker is running nothing
moves until one starts, so the page stops refreshing and says to start one with `fcon worker` and
reload (nothing waits forever; the owner, 23-Dec-2026).

Rejected: waiting before answering (up to 45 seconds of a blank page); leaving it to the sweeper
alone (up to 30 seconds more of "installing"); finishing it when the page is read (a read that
writes, recorded as whoever looked).

### 5. The words for a state come from the service, for the page and the command

`registry.state_words` gives a package's state in words, and
`worker.listing.unhosted_words` the line for a version no worker hosts. `fcon packages`,
`fcon workers` and the pages print them. The page cuts a failed switch's error to one line in the
list and shows it whole on the package's page.

Rejected: the same words written twice, checked by a test (they part at the first edit).

### 6. A flow's last run is read by an index of its own

The list of flows reads each flow's newest run. A migration adds the index
`run_flow_created_at` on tenant, flow, start and id; without it the database would walk every
flow's runs to find the last one of a flow that rarely runs.

`run_flow_id` (tenant, flow) is then a prefix of it; it stays, since a migration here only adds.

Rejected: the last run kept on the flow's row (a write more for every run, and a second truth).

## Threats (security-baseline)

- A viewer opens or posts to a page by its address: every page and action requires its right in the
  service, a refusal is audited (tests: each page and each action as a viewer).
- Another site posts a form: the gate checks the form token and the Origin for every POST, these
  included (test: a post without the token).
- A name or an error from a package's code holds HTML: templates escape everything, and no script
  is inline (test: a last error holding a tag).
- Another tenant's package, flow or worker is named in an address: every query carries the
  request's tenant; one not found answers 404 (tests: another tenant's package and flow).
- A setting other than the schedule and time zone is posted: the route takes only those two and the
  switch, 404 for any other (test).
- A publishing token: pages need a session, not a token.

## Risks / Trade-offs

- An install pressed keeps one of the server's threads for up to 45 seconds, as each
  `fcon install` does; the pages keep four at most, so that they always answer.
- Anyone can add `refreshed` to an address, but it can only make a request count as no use, never
  keep a session open. A person who reloads a refreshed address by hand is not counted as using
  it either, until they follow a link or press a button.
- Until #114, a viewer sees the items Packages and Flows and is refused, as with Connections.

## Migration Plan

One migration that only adds an index. The previous release ignores it.

## Open Questions

Answered by the owner on #173 (23-Dec-2026): the time zone beside the schedule, Cancel and Try
again, and the other points of the issue's comment are accepted; the refresh is not use (above).
