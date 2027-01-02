# deliveries Specification

## Purpose
A dataset's new versions go to each of its routes, such as a shop's orders going to a warehouse.
A route is one destination a dataset is sent to; a slice is one part of a dataset, such as one
shop's orders of one day. A delivery is one version of a slice on its way to one route. The hub
keeps a ledger of every delivery: its state, each attempt, the exact records sent and what the
destination answered for each, so an operator can see what happened and nothing fails silently.
Each version takes effect on a route once, in order within its slice, even when a process dies
part-way; a problem with one slice or one record stops only that slice or that record. A record
the destination refuses is *set aside*: kept apart with its reason until someone sends it again
or dismisses it. A *hold* is work waiting for a person who may approve it. Until the deliver task
runs on workers, a developer delivers a route's waiting versions from the command line. Covers
R3.1, R3.7, R3.11, R3.25, R3.26, R5.5, R6.3, R6.4, R6.6, R6.7, R6.9, R6.10, R6.11, R7.5, R7.19,
R7.23, R8.2, R8.3 and R8.12, with the hard cases HC-01, HC-06, HC-09, HC-10, HC-11 and HC-15.

## Requirements

### Requirement: Each new version waits for each route
The system SHALL give each new version of a slice a delivery to every route of its dataset that is switched on, and none to a route that is switched off.

#### Scenario: A new version waits for the warehouse

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
When the user reads orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
Then the route "warehouse" has 1 delivery, of version 1 of "Shop 12 · 18 Oct 2026", waiting
```

#### Scenario: A switched-off route gets nothing

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the route "warehouse" is switched off
When the user reads orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
Then the route "warehouse" has no deliveries
```

### Requirement: A paused route keeps its versions until it resumes
The system SHALL keep the deliveries of a paused route waiting, and send them in order once the pause ends.

#### Scenario: The warehouse paused for the night

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the route "warehouse" is paused
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the pause ends, and the user delivers to the warehouse
Then the delivery of version 1 is applied
```

### Requirement: A delivery counts what the destination did with each record
The system SHALL count each delivery's records as applied, already current at the destination, refused, set aside, waiting for approval or a parent, or replaced.

#### Scenario: The warehouse already has one order

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse already holds order 1001 as it is
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user delivers to the warehouse
Then the delivery of version 1 is applied, with 2 applied and 1 already current
```

### Requirement: A refused record is set aside while the rest go on
The system SHALL set aside a record the destination refuses, with the destination's reason, and apply the delivery's other records.

#### Scenario: The warehouse refuses one order

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user delivers to the warehouse
Then the delivery of version 1 is applied, with 2 applied and 1 refused
And order 1003 is set aside on the route "warehouse", saying "unknown product"
```

### Requirement: See what was sent and what was answered
The system SHALL show, for any record of a delivery, what the hub received, what it sent and what the destination answered.

#### Scenario: Following an order on the warehouse route

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the user follows order 1002 on the route "warehouse"
Then it shows the order as received, as sent, and the warehouse's answer "applied"
```

### Requirement: A destination that is down never stops reading
The system SHALL keep storing what is read while a destination is down, record each failed attempt with its reason, secrets removed, and deliver what waited once the destination is back.

#### Scenario: The warehouse catches up after it was down

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read the same three orders again, with order 1002's amount changed
When the warehouse is back, and the user sends the failed delivery of version 1 again and delivers to the warehouse
Then the deliveries of versions 1 and 2 are applied
And the delivery of version 1 shows a failed attempt, saying the warehouse could not be reached
```

### Requirement: A slice's versions go in order
The system SHALL start a slice's delivery on a route only once every earlier delivery of that slice on that route is done, and show which one it waits behind; other slices and routes go on. The next one goes as soon as the one in front of it is done, not a minute later.

#### Scenario: A later version waits behind a failed one

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has read order 1004 of shop 12, ordered on 19 Oct 2026
And the user has read the same three orders of 18 Oct again, with order 1002's amount changed
When the user delivers to the warehouse
Then the delivery of version 1 of "Shop 12 · 18 Oct 2026" is failed
And the delivery of version 2 of "Shop 12 · 18 Oct 2026" is waiting behind version 1
And the delivery of version 1 of "Shop 12 · 19 Oct 2026" is applied
```

### Requirement: Nothing is sent twice after a crash or a deploy
The system SHALL resume a delivery a worker left part-way, when it was killed or stopped, without sending again what the destination already took.

#### Scenario: A worker killed before the hub recorded what the warehouse took posts each order once

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse" in blocks of 2
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the worker delivering was killed after the warehouse took the first two orders, before the hub recorded them
When the user delivers to the warehouse
Then the delivery of version 1 is applied
And the warehouse holds one posting each of orders 1001, 1002 and 1003
```

#### Scenario: A delivery a killed worker left part-way goes on from where it stopped

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse" in blocks of 2
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the worker delivering was killed after the hub recorded the first two orders
When the user delivers to the warehouse
Then the delivery of version 1 is applied
And the warehouse holds one posting each of orders 1001, 1002 and 1003
And the warehouse wrote orders 1001 and 1002 only once, before the worker was killed
```

### Requirement: An operator reverses a delivery
The system SHALL let an operator reverse an applied delivery, with a reason, on a route whose destination can undo what it did, and refuse it on any other route.

#### Scenario: Postings reversed on request

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the user reverses the delivery of version 1, saying "posted to the wrong period", and delivers to the warehouse
Then the delivery of version 1 is reversed, saying "posted to the wrong period"
And the warehouse holds no posting of orders 1001, 1002 and 1003
```

### Requirement: A stuck undo is tried again or given up
The system SHALL let an operator try again, or give up, an undo the destination kept refusing, from the delivery's page and always saying why. Giving up leaves the delivery as it was applied, and says the destination may be left half undone.

#### Scenario: The undo of shop 12's postings goes through once tried again

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse refuses every undo
And an operator is signed in to the dashboard
When the user reverses the delivery of version 1, saying "posted to the wrong period", and delivers to the warehouse
Then the page of the delivery shows its undo stuck, saying the warehouse refused it
When the warehouse takes undos again, and the operator tries the undo of version 1 again on its page, saying "period reopened", and delivers to the warehouse
Then the warehouse holds no posting of orders 1001, 1002 and 1003
```

#### Scenario: The stuck undo of shop 12's postings given up

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse refuses every undo
And an operator is signed in to the dashboard
When the user reverses the delivery of version 1, saying "posted to the wrong period", and delivers to the warehouse
And the operator gives up the undo of version 1 on its page without a reason
Then the operator is asked for a reason
When the operator gives up the undo of version 1 on its page, saying "left as posted"
Then the page of the delivery shows it applied, saying "left as posted", and that the warehouse may be left half undone
```

### Requirement: A moved record leaves its old slice on a route that replaces whole slices
The system SHALL send a route that replaces whole slices the old slice of a record that moved, without that record.

#### Scenario: A moved order leaves its old day at the warehouse

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse", which replaces whole slices
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read order 1002 again, now ordered on 19 Oct 2026
When the user delivers to the warehouse
Then the warehouse's slice "Shop 12 · 18 Oct 2026" holds orders 1001 and 1003
And the warehouse's slice "Shop 12 · 19 Oct 2026" holds order 1002
```

### Requirement: Skip a delivery
The system SHALL let an operator skip a waiting or failed delivery with a reason, so the slice's later versions go on; a skipped failed delivery's slice is sent to the route as it stood at that version. The audit log keeps who skipped it and why.

#### Scenario: A failed delivery skipped

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the warehouse takes that slice again, and the user skips the delivery of version 1, saying "sent by hand", and delivers to the warehouse
Then the delivery of version 1 is skipped, saying "sent by hand"
And the warehouse holds orders 1001, 1002 and 1003
```

### Requirement: Supersede a failed delivery
The system SHALL let an operator, or the route itself when its setting says so, supersede a failed delivery by a later version that holds the whole slice, and refuse a later version that holds only changes. An operator always says why, and the audit log keeps who did it.

#### Scenario: A failed delivery superseded by a complete read

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read that slice in full, and it returns orders 1001 and 1002 only
When the warehouse is back, and the user supersedes the failed delivery of version 1 by version 2, and delivers to the warehouse
Then the delivery of version 1 is superseded by version 2
And the warehouse holds orders 1001 and 1002 only
```

#### Scenario: A version of changes only cannot supersede

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read the same three orders again, with order 1002's amount changed
When the user supersedes the failed delivery of version 1 by version 2
Then the command fails, saying version 2 holds only changes
```

### Requirement: Replay a kept version
The system SHALL let an operator replay a kept version to a route as a new delivery, with a reason, and refuse it, naming the newer version, while a newer version of that slice is waiting, applying or applied on that route.

#### Scenario: The latest version replayed

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the user replays version 1 to the warehouse, saying "the warehouse lost a day", and delivers to the warehouse
Then the route "warehouse" has a replay of version 1, applied, saying "the warehouse lost a day"
```

#### Scenario: Replaying an older version is refused

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has read the same three orders again, with order 1002's amount changed
And the user has delivered to the warehouse
When the user replays version 1 to the warehouse, saying "the warehouse lost a day"
Then the replay is refused, naming version 2 as applied on the route
```

### Requirement: A route added to a live flow starts from the current state
The system SHALL start a route added to a dataset that already has versions, or switched on again, from the current state of each slice, then send it every later version; a route switched on again says when it restarted.

#### Scenario: The ledger first receives the current orders, then follows live

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has read the same three orders again, with order 1002's amount changed
When the route "ledger" is added to the dataset
And the user reads order 1004 of shop 12, ordered on 18 Oct 2026
Then the route "ledger" has a starting delivery of "Shop 12 · 18 Oct 2026" with 3 orders, followed by version 3
```

#### Scenario: A route switched on again says it restarted

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the route "warehouse" is switched off
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the route "warehouse" is switched on again
Then the route "warehouse" has a starting delivery of "Shop 12 · 18 Oct 2026" with 3 orders
And the route "warehouse" says it restarted from the current state, with the date
```

### Requirement: Send a set-aside record again, or dismiss it
The system SHALL let an operator send a record set aside on a route again once its cause is fixed, or dismiss it with a reason.

#### Scenario: A set-aside order sent again

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse now takes order 1003
When the user sends order 1003's set-aside record again, and delivers to the warehouse
Then order 1003's set-aside record on the route "warehouse" is resolved
```

#### Scenario: A set-aside order dismissed

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the user dismisses order 1003's set-aside record, saying "a test order"
Then order 1003's set-aside record on the route "warehouse" is dismissed, saying "a test order"
```

### Requirement: A newer version replaces a set-aside record
The system SHALL resolve a record set aside on a route as replaced once a newer version of that record reaches the route.

#### Scenario: A refused order is replaced by its next version

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse now takes order 1003
When the user reads order 1003 again, with its amount changed, and delivers to the warehouse
Then order 1003's set-aside record on the route "warehouse" is replaced
```

### Requirement: A set-aside record the route already has is closed
The system SHALL close a record set aside on a route as already delivered once the route has taken that record at the same version, so it is not offered to be sent again; a record sent again that the route sends nothing for is closed too, never left being sent again.

#### Scenario: A set-aside order the warehouse got since is closed as already delivered

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse now takes order 1003
When the user replays version 1 to the warehouse, saying "the product list was fixed", and delivers to the warehouse
Then order 1003's set-aside record on the route "warehouse" is resolved, saying "already delivered"
```

### Requirement: Each record's id at the destination is kept
The system SHALL keep, per route, the id the destination gave each record, so a later change updates that record there, and let an operator look it up and correct it with a reason.

#### Scenario: An update goes to the id the warehouse gave

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the user reads order 1002 again, with its amount changed, and delivers to the warehouse
Then the warehouse's id for order 1002 is the one it gave first
And the warehouse holds one posting of order 1002, with the new amount
```

#### Scenario: An operator corrects an id

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the user corrects the warehouse's id for order 1002 to "W-77", saying "merged at the warehouse"
Then the warehouse's id for order 1002 is "W-77"
```

### Requirement: A child record waits for its parent
The system SHALL hold back a record of a route that names a parent route until its parent record has reached that route, then send it; a route that names no parent never waits.

#### Scenario: An order line waits for its order

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And a dataset of order lines, delivered to the route "warehouse-lines", whose parent is the order on "warehouse"
And the user has read order line 1 of order 1001
And the user has delivered the order lines to the warehouse
And order line 1 waits for order 1001
When the user reads order 1001 of shop 12, ordered on 18 Oct 2026, and delivers to the warehouse
Then order line 1 has reached the warehouse
```

### Requirement: A child whose parent never comes is set aside
The system SHALL set aside a child record still waiting after its route's wait limit, an operator's setting, as "parent missing", naming its parent.

#### Scenario: A line whose order never comes is set aside

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And a dataset of order lines, delivered to the route "warehouse-lines", whose parent is the order on "warehouse", waiting at most 1 second
And the user has read order line 1 of order 1001
And the user has delivered the order lines to the warehouse
When the wait limit has passed, and the user delivers the order lines to the warehouse
Then order line 1 is set aside on the route "warehouse-lines" as "parent missing", naming order 1001
```

### Requirement: One store's outage holds back only that store
The system SHALL deliver each version of a dataset fanned out over the table to every row's route, each on its own, so a row whose system is down fails and retries alone while the others are applied.

#### Scenario: Store 2's system is down

```gherkin
Given the flow "store-prices" sends the prices to every store's own route
And the system of "store-02" is down
And a worker for the package is running
When the operator starts a run of the flow "store-prices"
Then the deliveries of the price version to "store-pos-store-01" and "store-pos-store-03" are applied
And the delivery to "store-pos-store-02" is failed, to be tried again
When the system of "store-02" is back
Then the delivery to "store-pos-store-02" is applied
```

### Requirement: The Routes pages are an operator's
The system SHALL show the Routes pages only to an operator or anyone above, and refuse a viewer who opens or posts to one.

#### Scenario: A viewer is refused the Routes page

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And a viewer is signed in to the dashboard
When the viewer opens the Routes page
Then the viewer is refused the page
And a pause of the route "warehouse" the viewer sends is refused
```

### Requirement: The Routes page shows what each route has waiting, failed and set aside
The system SHALL list, on the Routes page, each route with its dataset and destination, whether it is on, off or paused, how much waits, is held, has failed or is set aside, and its last delivery.

#### Scenario: One order of the warehouse route is set aside

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the Routes page
Then it lists the route "warehouse", on, with 1 record set aside and its last delivery applied
```

### Requirement: An operator pauses, resumes and switches a route on its page
The system SHALL let an operator pause a route for a chosen time, resume it, and switch it off or on, on the route's page, after giving a reason where the environment needs one.

#### Scenario: The warehouse route paused for an hour, then resumed

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And an operator is signed in to the dashboard
When the operator pauses the route "warehouse" for 1 hour on its page
Then the page of the route shows it paused for an hour
When the operator resumes the route "warehouse" on its page
Then the page of the route shows it on
```

#### Scenario: A double click switches a route off once

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks the switch of the route "warehouse"
Then the route "warehouse" is off, changed once
```

### Requirement: A route's failed deliveries are grouped by their error
The system SHALL list a route's deliveries newest first, a page at a time, and group the failed ones, and those being tried again, by what went wrong, counting each apart.

#### Scenario: The deliveries that failed while the warehouse was down

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001 and 1002 of shop 12, ordered on 18 Oct 2026
And the user has read order 2001 of shop 13, ordered on 18 Oct 2026
And the warehouse is down
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the page of the route "warehouse"
Then it groups 2 failed deliveries under one error, saying the warehouse could not be reached
And choosing that error lists those 2 deliveries
```

#### Scenario: A delivery being tried again is counted apart

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse asks to be tried again, once
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the page of the route "warehouse"
Then it groups 1 delivery being tried again under one error, saying the warehouse asks to be tried again
```

### Requirement: A delivery's page shows what the destination answered
The system SHALL show a delivery's attempts, its counts and the destination's answer for each record, without what was sent.

#### Scenario: The answer for the refused order

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the delivery of version 1 from the page of the route "warehouse"
Then the page of the delivery shows 1 attempt, 2 applied and 1 refused
And it shows order 1003 refused, saying "unknown product"
```

### Requirement: Set-aside records sent again or dismissed on the pages
The system SHALL let an operator send a set-aside record again, or dismiss it with a reason, from the page of its route, giving a reason for sending again too where the environment needs one.

#### Scenario: Order 1003 sent again with a double click

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks sending order 1003 again on the page of the route "warehouse"
Then the page of the route shows order 1003 being sent again
And the route "warehouse" has 1 delivery more, waiting
```

#### Scenario: Order 1003 dismissed needs a reason

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator dismisses order 1003 on the page of the route "warehouse" without a reason
Then the operator is asked for a reason
When the operator dismisses order 1003 on the page of the route "warehouse", saying "test order"
Then the page of the route shows order 1003 dismissed, saying "test order"
```

### Requirement: Skip a delivery on its page
The system SHALL let an operator skip a waiting, held or failed delivery from its page, always saying why; the audit log keeps who skipped it and why. A delivery being tried again is skipped only between its tries, never while a try is sending; the operator is warned that the destination may already hold part of what an earlier try sent, and the skip says so.

#### Scenario: The failed delivery of shop 12 skipped on its page

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator skips the delivery of version 1 on its page without a reason
Then the operator is asked for a reason
When the operator skips the delivery of version 1 on its page, saying "sent by hand"
Then the page of the delivery shows it skipped, saying "sent by hand"
```

#### Scenario: The delivery of shop 12 skipped between its tries

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse asks to be tried again, once
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator skips the delivery of version 1 on its page, saying "sent by hand"
Then the page of the delivery shows it skipped, saying "sent by hand (an earlier try may have sent part of it)"
```

### Requirement: Supersede a failed delivery on its page
The system SHALL let an operator supersede a failed delivery from its page by a later delivery of its slice that holds the whole slice, always saying why.

#### Scenario: Version 1 superseded by the complete read on its page

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read that slice in full, and it returns orders 1001 and 1002 only
And an operator is signed in to the dashboard
When the operator supersedes the delivery of version 1 by version 2 on its page, saying "the full read holds it"
Then the page of the delivery shows it superseded by version 2
```

### Requirement: A delivery being tried again says when it tries next
The system SHALL show a delivery whose last try failed with an error worth trying again, and that has tries left, as being tried again: which try it was, the error, and when it tries next when that is known.

#### Scenario: The warehouse asked to be tried again

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse asks to be tried again, once
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the delivery of version 1 from the page of the route "warehouse"
Then the page of the delivery shows it retrying after try 1, saying the warehouse asks to be tried again
```

### Requirement: A version whose stored records are gone is marked lost
The system SHALL check that a version's stored records are all there before a delivery sends it or a read uses it, and mark a version missing any of them lost, with its deliveries, each saying what to do instead of sending part of it. This can happen after a database restore that left some of the stored records out.

#### Scenario: Version 1's delivery is lost after a restore

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the stored records of version 1 are gone, as after a database restore
When the user delivers to the warehouse
Then the delivery of version 1 is lost, saying its orders come again only when they change at the source
And the warehouse holds no posting of orders 1001, 1002 and 1003
```
