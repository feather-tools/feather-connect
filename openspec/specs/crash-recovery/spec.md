# crash-recovery Specification

## Purpose
A server, a worker or the database can stop at any moment without warning: a machine loses power, or a
process is killed. The work it held must go on by itself once something is running again. *Lost* means
an event the hub said it took, or a record it read, whose newest state never reaches a destination.
*Doubled* means one change that takes effect twice at a destination. After a crash the hub may send a
change again when it can't know whether the destination took it; the destination recognises the
repeat, in the way its connector declares, so it still takes effect once. A sender only knows that an
event was taken once it has the hub's answer; with no answer, it sends the same event again, under the
same id. Covers R6.1, R6.3, Q-04 and Q-05.

## Requirements

### Requirement: An event the hub answered for is never lost
The system SHALL deliver every event it answered that it took, even when all of it stops right after the answer.

#### Scenario: Everything is killed right after the answer

```gherkin
Given the shop's webhook sends its orders to the hub, which delivers them to the route "warehouse"
And the hub has answered that it took the event "evt-1" with order 1001, status "paid"
When the server and the worker are killed at once, before the order is read, and started again
Then within 3 minutes the warehouse holds one posting of order 1001, status "paid"
```

### Requirement: An event with no answer can be sent again
The system SHALL take an event sent again after a crash once, whether or not the crash came after it was kept.

#### Scenario: The server is killed before it kept the event

```gherkin
Given the shop's webhook sends its orders to the hub, which delivers them to the route "warehouse"
And the server was killed while the shop sent the event "evt-1" with order 1001, status "paid", before it was kept
When the server is started again and the shop sends the event "evt-1" again
Then the hub answers the shop that it took 1 event
And within 3 minutes the warehouse holds one posting of order 1001, status "paid"
```

#### Scenario: The server is killed after it kept the event, before its answer arrived

```gherkin
Given the shop's webhook sends its orders to the hub, which delivers them to the route "warehouse"
And the server was killed after it kept the event "evt-1" with order 1001, status "paid", before its answer reached the shop
When the server is started again and the shop sends the event "evt-1" again
Then the hub answers the shop that it took no event and counted 1 repeat
And within 3 minutes the warehouse holds one posting of order 1001, status "paid"
```

### Requirement: Another worker takes over a killed worker's work
The system SHALL give the work a killed worker held to another worker, which finishes it with no one's help.

#### Scenario Outline: A worker is killed while it holds order 1001

```gherkin
Given the orders of the shop are delivered to the route "warehouse"
And two workers are running
When the worker that is <doing> is killed
Then within 3 minutes the warehouse holds one posting of order 1001, status "paid"
And no work is left waiting or failed

Examples:
  | doing                                                    |
  | asking the shop for order 1001, which an event named     |
  | reading the shop's orders in their normal scheduled poll |
  | changing order 1001 into the warehouse's own form        |
  | waiting for the warehouse to answer for order 1001       |
```

### Requirement: A long comparison goes on after a crash
The system SHALL finish a full comparison whose worker was killed, whether it was still reading or already sending what changed, and never put an older copy over an event's newer one that came meanwhile.

#### Scenario: The worker is killed half-way through reading 20,000 orders

```gherkin
Given the warehouse holds 20,000 orders, of which the shop has since changed 12,000 and removed 1,000 without sending an event
And the operator has said that a mass delete on "warehouse" is over 5,000 records
And two workers are running
And a comparison of the orders has read half of them, order 1001 among them as "paid"
When the worker reading them is killed, and the shop ships order 1001 and sends an event naming it
Then within 10 minutes the warehouse holds order 1001, status "shipped", and every other order as the shop has it
And the warehouse holds no order the shop removed
And no order reached the warehouse in an older state after a newer one
```

#### Scenario: The worker is killed while it sends the 12,000 changes

```gherkin
Given the warehouse holds 20,000 orders, of which the shop has since changed 12,000 and removed 1,000 without sending an event
And the operator has said that a mass delete on "warehouse" is over 5,000 records
And two workers are running
And the comparison of the orders has ended, and the warehouse has taken the first 5,000 of its changes
When the worker sending them is killed, and the shop ships order 1001 and sends an event naming it
Then within 10 minutes the warehouse holds order 1001, status "shipped", and every other order as the shop has it
And no change took effect twice at the warehouse
```

### Requirement: A change that waits for approval survives a crash
The system SHALL keep a change waiting for its approver through a crash, and send it once when it is approved.

#### Scenario: Everything is killed while a doubled price waits

```gherkin
Given the new price of item 1001 waits for approval on the route "tills", because it doubled
When the server and the worker are killed at once, and started again
Then the new price of item 1001 still waits, and the tills still have the old one
And once it is approved, within 3 minutes the tills have the new price, sent once
```

#### Scenario: Everything is killed just after the approval

```gherkin
Given the new price of item 1001 waits for approval on the route "tills", because it doubled
And the approver has approved it, and it is not sent yet
When the server and the worker are killed at once, and started again
Then within 3 minutes the tills have the new price of item 1001, sent once
And nothing asks for its approval again
```

### Requirement: Work goes on after the database restarts
The system SHALL carry on by itself once its database is back, with each read or delivery under way tried again at most once.

#### Scenario: The database is killed while orders are read and sent

```gherkin
Given the orders of shop 12 and shop 13 are delivered to the route "warehouse"
And a worker is reading order 1002 of shop 13 while it waits for the warehouse to answer for order 1001 of shop 12
When the database is killed, and started again 10 seconds later
Then within 5 minutes the warehouse holds one posting each of orders 1001 and 1002
And shop 13 was asked for order 1002, and the warehouse sent order 1001, at most twice
```

### Requirement: A slow connection to the database loses nothing
The system SHALL deliver each change once over a slow connection to its database, only later.

#### Scenario: Every answer of the database takes a tenth of a second longer

```gherkin
Given the orders of the shop are delivered to the route "warehouse"
And every answer of the database takes a tenth of a second longer than usual
When the shop sends 20 orders in one request
Then within 5 minutes the warehouse holds one posting of each of the 20 orders
And no work is left waiting or failed
```
