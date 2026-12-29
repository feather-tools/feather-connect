## Why

An operator who opens a delivery that went wrong can retry it, but can't skip it or have a later
delivery take its place: those exist only as `fcon data skip` and `fcon data supersede`, which act
on the database directly and which build 3 of issue 209 removes. A delivery being tried again looks
like one being sent now, and the route's error table counts only the failed ones. A record's page
says a record failed on a route but not why. And a program or an agent with a token can retry a
task, but can't list, read or act on deliveries and set-aside records at all (issue 209, point 12b,
the owner's decision of 29-Dec-2026).

What people get: every action on a delivery or a set-aside record is on its page and in the API,
for operators and above, audited under the person's or the token's name, so nothing is lost when
the `fcon data` commands go. A delivery being tried again says which try it is, its last error and
when it tries next; a record's page says why it failed or was refused.

## What Changes

- A delivery's page gets Skip and Supersede beside Retry, each with a reason that is always asked.
  Supersede offers the later deliveries of the same slice that hold everything.
- A delivery whose last try ended with a passing error, with tries left, shows as **retrying**:
  "Retrying: try N of M, last error ⟨text⟩, next try at ⟨time⟩", on its page and its route's list.
  The route's error table counts failed and retrying deliveries per error.
- A record's page shows an operator the failed delivery's last error, or the retrying line, beside
  the record's state on the route. A viewer keeps the short state.
- API routes list a route's deliveries and set-aside records, read a delivery, and retry, skip,
  supersede, send again and dismiss, each at the row version read; `fcon deliveries …` server
  commands call them with a token.

No delivery logic changes: the ledger's moves are the ones `fcon data` makes today. The `fcon data`
commands stay; build 3 removes them. Email alerts stay #127.

How we will know it is broken: every action writes its audit record, naming who acted and the
reason, and a refused one is audited as refused. Nothing new to log, measure or alert on.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `deliveries`: skip and supersede from a delivery's page; a retrying delivery says so; the error
  table counts retrying deliveries.
- `stored-data`: a record's page tells an operator why a record failed on a route.
- `server-commands`: an operator lists and acts on deliveries and set-aside records with a token.
