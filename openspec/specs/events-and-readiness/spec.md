# events-and-readiness Specification

## Purpose
Some sources push their changes to the hub as events, such as a shop telling the hub that order
1001 was paid. An event either carries the record itself, or only names it, so the hub fetches
the record as it is now. Events go through the same path as every read: a few seconds after they
arrive they are kept as a version of their slice and delivered to each route, in order. A flow
can also wait until the data it needs is complete for a period, such as a day, and is then
started once for that period; this is *readiness*. A period is *closed* when no more data is
expected for it, and a flow can be ready per value of a *split* field, such as each shop. The
*inbox* is where events wait until they are kept as a version; a record that cannot be taken is
*set aside*, kept apart with its reason. Data read for a period after its flow started is *late*.
An operator can change how many times a fetch is tried, what late data does, and the *readiness
interval*: how long a flow waits at least between two starts. A system sends its events as
webhooks (the webhooks capability), or a developer sends them from the command line. Covers R3.2's pushed events, R3.7's order per key, R3.13, R3.19, R5.2, R5.3 and
R8.4, with the hard cases HC-13, HC-14, HC-16, HC-17 and the event half of HC-21.

## Requirements

### Requirement: An event is kept the moment it arrives
The system SHALL keep each event it is sent at once, whatever its routes are doing, and deliver it a few seconds later.

#### Scenario: Order 1001's event reaches the warehouse

```gherkin
Given a dataset of orders pushed by the shop as events, delivered to the route "warehouse"
When the shop sends the event "evt-1" with order 1001, status "paid"
Then the event "evt-1" is kept at once
And within 30 seconds the warehouse holds order 1001, status "paid"
```

#### Scenario: An event is delivered while a long read is under way

```gherkin
Given a dataset of orders pushed by the shop as events, delivered to the route "warehouse"
And a read of the shop's products is still running
When the shop sends the event "evt-1" with order 1001, status "paid"
Then within 30 seconds the warehouse holds order 1001, status "paid"
And the read of the shop's products is still running
```

### Requirement: An event sent twice is taken once
The system SHALL take an event once by its id within its dataset, and count each repeat.

#### Scenario: Order 1001 is written once, its repeat counted

```gherkin
Given a dataset of orders pushed by the shop as events, delivered to the route "warehouse"
When the shop sends the event "evt-1" with order 1001, status "paid", twice
Then within 30 seconds the warehouse holds order 1001, status "paid", written once
And the inbox counts 1 repeat of the event "evt-1"
```

### Requirement: A record's last event counts
The system SHALL apply a record's events in the source's own order, by their numbers or, when the source gives none, by their own times, so an event older than the one already kept for that record never overwrites it, even when it arrives later.

#### Scenario: The shipped event arrives before the paid one

```gherkin
Given a dataset of orders pushed by the shop as events, delivered to the route "warehouse"
When the shop sends order 1001, status "shipped", numbered 2, and then order 1001, status "paid", numbered 1
Then within 30 seconds the warehouse holds order 1001, status "shipped"
```

#### Scenario: A retried 10:00 price arrives after the 10:05 one

```gherkin
Given a dataset of orders pushed by the shop as events, delivered to the route "warehouse"
And the shop sent order 1001 with the price 25.00 at 10:05, and it reached the warehouse
When the shop sends order 1001 with the price 20.00 at 10:00 again
Then the warehouse still holds order 1001 with the price 25.00
```

### Requirement: An event that names a record fetches it as it is now
The system SHALL fetch the current record of each key that trigger events name, once per key however many events named it, and deliver what it fetched; a record the source no longer has is deleted. An event that sends the whole record, or says it was deleted, to a dataset whose source fetches is taken by its key alone and fetched the same way: the rest is dropped, never stored; only an event with no key to be found, or whose key and record's key differ, is refused.

#### Scenario: Order 1001 is fetched once

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop's system holds order 1001, status "shipped"
When the shop sends ten events naming order 1001 at once
Then within 30 seconds the warehouse holds order 1001, status "shipped"
And the shop's system was asked for order 1001 once
```

#### Scenario: Order 1001 sent whole is fetched as it is now

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop's system holds order 1001, status "shipped"
When the shop sends order 1001 whole, status "paid"
Then within 30 seconds the warehouse holds order 1001, status "shipped"
```

#### Scenario: An order the shop no longer has is deleted

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the warehouse holds order 1001, which the shop's system no longer has
When the shop sends an event naming order 1001
Then within 30 seconds order 1001 is deleted at the warehouse
```

### Requirement: Events wait while their source is down
The system SHALL keep events whose record cannot be fetched waiting in the inbox, never lost, and fetch them again later.

#### Scenario: The shop's system is back

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop's system is down
When the shop sends an event naming order 1001
Then the inbox shows 1 event of orders waiting
And once the shop's system is back, holding order 1001, status "paid", the warehouse holds order 1001, status "paid"
```

### Requirement: Events that cannot be fetched are set aside
The system SHALL set aside an event's record as "fetch failed" once its fetch has kept failing for the dataset's retry time, or at once when its fetch fails for good.

#### Scenario: Order 1001 is set aside when the shop's system stays down

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the operator has set the retry time of orders to 0 seconds
And the shop's system is down
When the shop sends an event naming order 1001
Then within 30 seconds order 1001 is set aside, saying the fetch failed
And the inbox shows no event of orders waiting
```

#### Scenario: Order 1001 is set aside at once when the shop's system refuses it for good

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop's system refuses order 1001 for good
When the shop sends an event naming order 1001
Then within 30 seconds order 1001 is set aside, saying the fetch failed
And the shop's system was asked for order 1001 once
And the inbox shows no event of orders waiting
```

### Requirement: A burst of events catches up
The system SHALL keep every event of a burst and deliver each once, catching up within 5 minutes.

#### Scenario: A burst of 1,000 orders catches up

```gherkin
Given a dataset of orders pushed by the shop as events, delivered to the route "warehouse"
When the shop sends 1,000 events, one for each of 1,000 orders, in one burst
Then within 5 minutes the warehouse holds the 1,000 orders, each written once
And the inbox shows no event of orders waiting
```

### Requirement: A flow waits until its data is ready
The system SHALL start a flow that waits for its data only once every dataset it names is read through the period, and show what a period still waits for.

#### Scenario: The day's report waits for the order lines

```gherkin
Given the flow "daily-report" waits for orders and order lines, each read through the day
When the user reads the orders of 18 Oct 2026, after the day has ended
Then the day 18 Oct 2026 of "daily-report" is waiting for order lines
And "daily-report" has not started
```

#### Scenario: The report starts once orders and lines are both in

```gherkin
Given the flow "daily-report" waits for orders and order lines, each read through the day
When the user reads the orders, and then the order lines, of 18 Oct 2026, after the day has ended
Then "daily-report" has run once, for 18 Oct 2026
```

### Requirement: Waiting for readiness never holds back a route
The system SHALL deliver each dataset to its routes as it is read, whatever flow waits for it.

#### Scenario: The orders reach the warehouse before the lines are read

```gherkin
Given the flow "daily-report" waits for orders and order lines, each read through the day
And orders are delivered to the route "warehouse" by a flow of their own
When the user reads the orders of 18 Oct 2026, after the day has ended
Then the warehouse holds the orders of 18 Oct 2026
And the day 18 Oct 2026 of "daily-report" is waiting for order lines
```

### Requirement: A flow can wait for data to reach a route
The system SHALL treat a dataset named with a route as ready for a period only once that route has applied the versions that read it through.

#### Scenario: The report waits for the warehouse

```gherkin
Given the flow "daily-report" waits for orders delivered to the route "warehouse" through the day
And the warehouse is down
When the user reads the orders of 18 Oct 2026, after the day has ended
Then the day 18 Oct 2026 of "daily-report" is waiting for orders to reach "warehouse"
And once the warehouse is back and the orders are applied, "daily-report" has run once, for 18 Oct 2026
```

### Requirement: Each value of the split field is ready on its own
The system SHALL keep a period's readiness per value of the flow's split field, so each value starts the flow on its own.

#### Scenario: Shop 12 is ready before shop 13

```gherkin
Given the flow "daily-report" waits for orders read through the day, split by shop
And the orders of shop 13 of 17 Oct 2026 were read
When the user reads the orders of shop 12 of 18 Oct 2026, after the day has ended, but none of shop 13
Then "daily-report" has run once, for shop 12 on 18 Oct 2026
And the day 18 Oct 2026 of "daily-report" for shop 13 is waiting for orders
```

### Requirement: An operator closes a period by hand
The system SHALL let an operator close a period, with a reason, so its data counts as read through at once.

#### Scenario: The operator closes a quiet day

```gherkin
Given the flow "daily-report" waits for orders read through the day, split by shop
And no orders of shop 13 were read for 18 Oct 2026
When the operator closes 18 Oct 2026 of "daily-report" for shop 13, giving the reason "shop closed for the holiday"
Then "daily-report" has run once, for shop 13 on 18 Oct 2026
And the audit log records the operator closing 18 Oct 2026 of "daily-report" for shop 13, with the reason
```

### Requirement: Pushed data is ready after a quiet time
The system SHALL count a dataset fed by events as read through a period once the period has ended and no event has arrived for the flow's quiet time, with none still waiting in the inbox.

#### Scenario: The report starts when the shop goes quiet

```gherkin
Given the flow "hourly-report" waits for orders pushed by the shop, read through each hour, with a quiet time of 10 seconds
When the shop sends events for orders 1001 and 1002 during an hour, and none for 10 seconds after it ends
Then "hourly-report" has run once, for that hour
```

#### Scenario: The report waits while an order cannot be fetched

```gherkin
Given the flow "hourly-report" waits for orders whose events only name the order, read through each hour, with a quiet time of 10 seconds
And the shop's system is down
When the shop sends an event naming order 1001 during an hour, and none for 10 seconds after it ends
Then that hour of "hourly-report" is waiting for orders
```

### Requirement: A ready period starts its flow exactly once
The system SHALL start a flow once per period and value of the split field, even when the server starting it is stopped part-way.

#### Scenario: The server is stopped while it starts the report

```gherkin
Given the flow "daily-report" waits for orders read through the day
And the orders of 18 Oct 2026 are read, after the day has ended
When the server starting "daily-report" is stopped while it starts it, and started again
Then "daily-report" has run once, for 18 Oct 2026
```

### Requirement: Late data can run the flow once more
The system SHALL start a flow once more for a period when late data is read for it and the dataset's late data is set to run again, and never a third time for that period.

#### Scenario: The report runs twice, never three times

```gherkin
Given the flow "daily-report" waits for orders read through the day
And the operator has set the late data of orders to "run again"
And "daily-report" has started for 18 Oct 2026
When the user reads a late order 1004 of 18 Oct 2026, and later the late order 1004 again with a new status
Then "daily-report" has run twice for 18 Oct 2026
```

### Requirement: Late data is warned about or ignored
The system SHALL warn about late data, unless the operator sets the dataset's late data to be ignored, and start the flow no more for it.

#### Scenario: A late order is warned about

```gherkin
Given the flow "daily-report" waits for orders read through the day
And "daily-report" has started for 18 Oct 2026
When the user reads a late order 1004 of 18 Oct 2026
Then the day 18 Oct 2026 of "daily-report" is warned about late orders
And "daily-report" has run once for 18 Oct 2026
```

#### Scenario: A late order is ignored

```gherkin
Given the flow "daily-report" waits for orders read through the day
And the operator has set the late data of orders to "ignore"
And "daily-report" has started for 18 Oct 2026
When the user reads a late order 1004 of 18 Oct 2026
Then the day 18 Oct 2026 of "daily-report" shows its late orders ignored
And "daily-report" has run once for 18 Oct 2026
```

### Requirement: A flow switched off does not start
The system SHALL leave the periods of a flow that is switched off waiting, saying why.

#### Scenario: The report is switched off

```gherkin
Given the flow "daily-report" waits for orders read through the day
And "daily-report" is switched off
When the user reads the orders of 18 Oct 2026, after the day has ended
Then the day 18 Oct 2026 of "daily-report" is waiting because the flow is switched off
And "daily-report" has not started
```

### Requirement: A flow is not started more often than its interval
The system SHALL start a flow that waits for its data no more often than the readiness interval of the datasets it waits for.

#### Scenario: The second ready day waits for the interval

```gherkin
Given the flow "daily-report" waits for orders read through the day
And the operator has set the readiness interval of orders to "1h"
When the user reads the orders of 17 and 18 Oct 2026, after both days have ended
Then "daily-report" has run once, for 17 Oct 2026
And the day 18 Oct 2026 of "daily-report" is ready, waiting for the readiness interval
```

### Requirement: A source can say a period is closed
The system SHALL count a dataset as read through every period that ends by the time its source says no more data will come, once the data read with that word is kept.

#### Scenario: The report starts when the shop closes the day

```gherkin
Given the flow "daily-report" waits for orders read through the day
When the user reads the orders of 18 Oct 2026 from a shop that says the day is closed
Then "daily-report" starts once for 18 Oct 2026
```

#### Scenario: The report waits while the shop has not closed the day

```gherkin
Given the flow "daily-report" waits for orders read through the day
When the user reads the orders of 18 Oct 2026 from a shop that says the day is closed through noon
Then the day 18 Oct 2026 of "daily-report" is waiting for orders
```

### Requirement: Pushed data whose source lists every record is compared in full on its schedule
The system SHALL read every record of a pushed dataset on its flow's schedule when its source can list them all and fetch one by its key, so a record whose event was lost is delivered and a record the source says it no longer has is deleted.

#### Scenario: An order whose event was lost reaches the warehouse

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And the shop's system holds order 1001, status "paid", whose event was lost
When the orders' scheduled comparison runs
Then within 60 seconds the warehouse holds order 1001, status "paid"
```

#### Scenario: An order the shop no longer lists is deleted

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And the warehouse holds order 1001, which the shop's system no longer has
When the orders' scheduled comparison runs
Then within 60 seconds order 1001 is deleted at the warehouse
```

### Requirement: Why a flow waits, on a page
The system SHALL show anyone signed in each period a flow waits for, and what it still waits for.

#### Scenario: The day's report waits for the order lines, on the page

```gherkin
Given the flow "daily-report" waits for orders and order lines, each read through the day
And the orders of 18 Oct 2026 are read, after the day has ended
And a viewer is signed in to the dashboard
When the viewer opens the readiness page
Then it shows the day 18 Oct 2026 of "daily-report" waiting for order lines
```

### Requirement: An event is delivered while its own dataset is compared
The system SHALL deliver an event within seconds even while a full comparison of the same dataset is running: a read of every record the source has, to find what was missed.

#### Scenario: Order 1001 ships during the comparison

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And the warehouse holds order 1001, status "paid"
And a comparison of the orders is running, and has read order 1001 as "paid"
When the shop ships order 1001 and sends an event naming it
Then within 30 seconds the warehouse holds order 1001, status "shipped"
And the comparison of the orders is still running
```

### Requirement: The newest copy of a record wins
The system SHALL never let what the source answered to an earlier question replace what it answered to a later one, whichever answer ends last.

#### Scenario: The comparison ends with an older copy of order 1001

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And a comparison of the orders is running, and has read order 1001 as "paid"
And the shop shipped order 1001 since, and its event reached the warehouse
When the comparison ends and is delivered
Then the warehouse still holds order 1001, status "shipped"
And the warehouse was never sent order 1001 as "paid" after "shipped"
```

#### Scenario: An order made during the comparison is kept

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And a comparison of the orders is running, and has read every order the shop had
And the shop made order 1002 since, and its event reached the warehouse
When the comparison ends and is delivered
Then the warehouse still holds order 1002
```

#### Scenario: An order removed during the comparison stays removed

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And a comparison of the orders is running, and has read order 1001 as "paid"
And the shop removed order 1001 since, and its event deleted it at the warehouse
When the comparison ends and is delivered
Then the warehouse still holds no order 1001
```

### Requirement: The hub asks again when it can't tell which copy is newer
The system SHALL ask the source for a record again when two reads of it overlapped and disagree, and take the newer answer.

#### Scenario: The shop is asked for order 1001 once more

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And a comparison of the orders is running, and has read order 1001 as "paid"
And the shop shipped order 1001 since, and its event reached the warehouse
When the comparison ends
Then within 30 seconds the shop's system was asked for order 1001 twice: for its event, and once more
And the warehouse holds order 1001, status "shipped"
And the inbox shows no event of orders waiting
```

### Requirement: Asking again ends
The system SHALL wait longer before each new question about a record that keeps changing while it is read, and set the record aside, saying so, once the dataset's retry time has passed.

#### Scenario: Order 1001 keeps changing and is set aside

```gherkin
Given a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route "warehouse"
And the operator has set the retry time of orders to 0 seconds
And the shop is being asked for order 1001, and has not answered
And a comparison that read order 1001 as "packed" ends meanwhile
When the shop answers that order 1001 is "shipped"
Then within 30 seconds order 1001 is set aside, saying it kept changing while it was read
And the inbox shows no event of orders waiting
```

### Requirement: A scheduled comparison needs a source that can fetch one record
The system SHALL refuse to compare pushed data on a schedule when its source can't fetch one record by its key, say what to add, and go on taking its events.

#### Scenario: The check refuses a shop that can only list its orders

```gherkin
Given a flow on a schedule, whose orders the shop pushes as events and can list in full, but not fetch one by one
When the developer checks the project
Then the check fails, saying the orders' source must be able to fetch an order by its key
```

#### Scenario: A schedule set by the operator can't compare either

```gherkin
Given a flow with no schedule, whose orders the shop pushes as events and can list in full, but not fetch one by one
And the operator has given the flow a schedule
When the orders' scheduled comparison runs
Then it fails, saying the orders' source must be able to fetch an order by its key
And an event with order 1001, status "paid", still reaches the warehouse within 30 seconds
```

### Requirement: An event's word deletes a record only where the source can't be asked
The system SHALL trust an event that says a record was deleted when the dataset's source can't fetch one record by its key, and otherwise ask the source.

#### Scenario: The shop's event says order 1001 was deleted

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can't fetch one by one, delivered to the route "warehouse"
And the warehouse holds order 1001, status "paid"
When the shop sends an event saying order 1001 was deleted
Then within 30 seconds order 1001 is deleted at the warehouse
```

#### Scenario: An event says order 1001 was deleted, which the shop still has

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the route "warehouse"
And the warehouse holds order 1001, status "paid", which the shop's system still has
When the shop sends an event saying order 1001 was deleted
Then the shop's system is asked for order 1001
And the warehouse still holds order 1001, status "paid"
```
