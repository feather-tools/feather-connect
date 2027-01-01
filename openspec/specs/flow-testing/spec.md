# Flow Testing

## Purpose
A developer tests a flow on their own machine, in one process, with no server or database: the
test gives the flow sample records from memory in place of its real source, runs it, and checks
what each destination received, which records were set aside (left out with a reason), which
wait for a person's approval (holds), and the ledger, the record of every attempt to send. A
connector's author uses the connector kit, a few ready-made checks, to prove their connector is
safe after a crash. Covers R1.4 and R1.6.

## Requirements

### Requirement: A flow's test sees what each destination received
The system SHALL run a flow in a test, against sample records given from memory and destinations kept in memory, and show what each destination received.

#### Scenario: The warehouse receives both orders

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, sent to the destination "dw"
When the test runs the flow
Then "dw" received orders 1001 and 1002
```

### Requirement: A second run sends only what changed
The system SHALL remember what a test's earlier runs read, so a later run sends only the records that changed, and a delete for a record gone from the source.

#### Scenario: Only the changed order is sent again

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, sent to the destination "dw"
And the test has run the flow once
When the total of order 1002 changes and the test runs the flow again
Then "dw" received order 1002 only
```

#### Scenario: An order gone from the source is deleted at the warehouse

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, read whole each time, sent to the destination "dw"
And the test has run the flow once
When order 1002 is gone from the source and the test runs the flow again
Then "dw" received a delete of order 1002
```

### Requirement: A record the destination refuses is set aside with its reason
The system SHALL set aside a record a destination refuses, with the destination's reason, and deliver the other records.

#### Scenario: The warehouse refuses order 1002

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, sent to the destination "dw"
And "dw" refuses order 1002, because "the total is negative"
When the test runs the flow
Then "dw" received order 1001 only
And order 1002 is set aside on "dw", because "the total is negative"
```

### Requirement: A destination that asks to try again gets the same idempotency keys
The system SHALL send the records again when a destination asks to try again, each with the same idempotency key, the key a destination uses to recognise a record it already has.

#### Scenario: Each attempt sends order 1001 with the same key

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, sent to the destination "dw"
And "dw" asks twice to try again in 5 minutes
When the test runs the flow
Then the ledger shows three attempts, each sending order 1001 with the same idempotency key
And "dw" received orders 1001 and 1002
```

### Requirement: A test waits on its own clock
The system SHALL wait between attempts on the test's own clock, so a test of retries takes no real time.

#### Scenario: The clock moves on 10 minutes at once

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, sent to the destination "dw"
And "dw" asks twice to try again in 5 minutes
When the test runs the flow
Then the test's clock moved on 10 minutes, with no real wait
```

### Requirement: A lasting error fails the delivery with its reason
The system SHALL stop sending to a destination that reports a lasting error, and show the delivery as failed with the destination's reason.

#### Scenario: The warehouse's table is missing

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, sent to the destination "dw"
And "dw" fails for good, because "the table is missing"
When the test runs the flow
Then the delivery to "dw" failed, because "the table is missing"
And "dw" received nothing
```

### Requirement: The connector kit proves a destination is safe to send to again after a crash
The system SHALL give a connector's author a check that crashes their destination halfway through a write, sends the records again, and fails when a record arrives twice.

#### Scenario: A destination that adds a second copy after a crash is caught

```gherkin
Given the developer's destination "crm" adds a new copy of a record each time it is sent one
When the connector kit crashes it halfway through writing orders 1001 and 1002, then sends them again
Then the check fails, saying order 1001 is at "crm" 2 times
```

#### Scenario: A destination that updates by key passes

```gherkin
Given the developer's destination "crm" updates each record by its key
When the connector kit crashes it halfway through writing orders 1001 and 1002, then sends them again
Then the check passes
```

### Requirement: The connector kit proves a destination is safe to send to again after it asks to try again
The system SHALL give a connector's author a check in which their destination writes part of the records and then asks to try again, sends them all again, and fails when a record arrives twice.

#### Scenario: A second copy after asking to try again is caught

```gherkin
Given the developer's destination "crm" adds a new copy of a record each time it is sent one
When the connector kit has it write order 1001 and then ask to try again, then sends orders 1001 and 1002 again
Then the check fails, saying order 1001 is at "crm" 2 times
```

### Requirement: The connector kit proves a source resumes from any position
The system SHALL give a connector's author a check that resumes their source from every position it gave and fails when a record is lost.

#### Scenario: A source that loses an order when it resumes is caught

```gherkin
Given the developer's source "shop" gives the orders 1001, 1002 and 1003 one at a time, and skips one order when it resumes
When the connector kit resumes it from each position it gave
Then the check fails, saying order 1002 is lost when the read resumes after order 1001
```

#### Scenario: A source that resumes where it stopped passes

```gherkin
Given the developer's source "shop" gives the orders 1001, 1002 and 1003 one at a time
When the connector kit resumes it from each position it gave
Then the check passes
```
