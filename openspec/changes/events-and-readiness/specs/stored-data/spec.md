# Stored Data

## ADDED Requirements

### Requirement: A row read again inside the look-back is taken once
The system SHALL deliver once a row that becomes visible late, inside the dataset's look-back, while rows read again unchanged are left out.

#### Scenario: Order 1003 turns up late

```gherkin
Given a dataset of orders read by their change time, with a look-back of 1 hour, delivered to the route "warehouse"
And the user has read orders 1001 and 1002, and they reached the warehouse
When order 1003 becomes visible with a change time before order 1002's, and the user reads the orders again
Then the warehouse holds order 1003, written once
And orders 1001 and 1002 were written once each
```

### Requirement: Records expire some days after every route took them
The system SHALL remove a version's records whole days at a time, once every route has applied, skipped or superseded the version and the dataset's keeping time has passed, and keep the version itself, marked expired.

#### Scenario: Order 1001's records expire

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and they reached the warehouse
When the keeping time of the orders' records has passed
Then version 1 of "Shop 12 · 18 Oct 2026" is expired, and its records are gone
And a replay of version 1 to the warehouse is refused, saying its records have expired
```

### Requirement: Records a route or a person still needs are kept
The system SHALL keep a version's records while a route has not yet taken the version, or while a hold or a set-aside record points to them, whatever their age.

#### Scenario: The warehouse has not taken the version

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the keeping time of the orders' records has passed
Then version 1 of "Shop 12 · 18 Oct 2026" still holds its records
```

#### Scenario: A set-aside order keeps its version

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and they reached the warehouse
When the keeping time of the orders' records has passed
Then version 1 of "Shop 12 · 18 Oct 2026" still holds its records
```

### Requirement: Old events expire
The system SHALL remove events from the inbox whole days at a time, the dataset's keeping time after they were kept as a version, never an event still waiting.

#### Scenario: Last month's event for order 1001 is gone

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop sent an event naming order 1001, which reached the warehouse
When the keeping time of the orders' events has passed
Then the event naming order 1001 is gone from the inbox
```

#### Scenario: A waiting event for order 1001 stays

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop's system is down when the shop sends an event naming order 1001
When the keeping time of the orders' events has passed
Then the event naming order 1001 still waits in the inbox
```

### Requirement: Destinations' answers expire
The system SHALL remove what was sent to a route and what it answered, whole days at a time, the route's keeping time after the answer.

#### Scenario: Last month's answers for order 1001 are gone

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and they reached the warehouse
When the keeping time of the warehouse's answers has passed
Then following order 1001 on the route "warehouse" shows it applied, with what was sent and answered no longer kept
```

### Requirement: Old task logs expire
The system SHALL delete the log lines of a flow's tasks once the flow's keeping time for logs has passed.

#### Scenario: Last month's log lines are gone

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, and its products, read whole on a worker that logged its read
When the keeping time of the flow's logs has passed
Then the read's log lines are gone
```
