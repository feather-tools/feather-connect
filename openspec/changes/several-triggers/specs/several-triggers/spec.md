# Several Triggers

## Purpose

A *trigger* is what tells the hub to look for changes in a dataset: a *poll* on a schedule, which asks the
source for what changed since last time; a *webhook*, the source telling the hub that a record changed; and a
*full comparison* on its own schedule, which lists every record to catch what the other two missed. One
dataset can have all three at once. Whatever finds a change, the hub asks the source for the record as it is
now and stores it once, so the routes get each change once and the newest version always wins. A dataset split
into *slices* (by shop, by day, or by a spread of its keys) is read once, and each record goes to its slice.
Covers R3.3, R3.4, R3.21 and R3.35.

## ADDED Requirements

### Requirement: A polled dataset can also take webhooks and a full comparison
The system SHALL let a developer add webhooks and a full comparison, a line each, to a dataset that is polled, and run all three on it.

#### Scenario: Orders polled, pushed and compared

```gherkin
Given a dataset of orders polled from the shop every minute, which also takes the shop's webhook and is compared in full every night, delivered to the route "warehouse"
When the user opens the dataset's page
Then the page shows its three triggers: the poll every minute, the webhook, and the full comparison every night
```

### Requirement: A trigger the source can't serve is refused
The system SHALL refuse, when the flow is checked, a webhook whose source can't fetch a record by its id, and a full comparison whose source can't list every record or fetch one by its id, saying why and what to add.

#### Scenario: A comparison of a shop that can't list its orders is refused

```gherkin
Given a flow whose orders are polled and compared in full every night, from a shop that can't list every order
When the developer checks the flow
Then the check refuses the full comparison, saying the source needs to list every record
```

### Requirement: Every trigger makes the same version
The system SHALL store a change once, whichever trigger finds it first: a second trigger that finds the same change adds no version and sends nothing again.

#### Scenario: Order 1001 found by the webhook, then by the poll

```gherkin
Given a dataset of orders polled from the shop, which also takes the shop's webhook, delivered to the route "warehouse"
And the shop's system changes order 1001 to "shipped"
When the shop's webhook names order 1001, and then the next poll runs
Then the dataset holds one new version of order 1001, status "shipped"
And the warehouse got order 1001 "shipped" once
```

### Requirement: A webhook is a notice to fetch
The system SHALL treat a webhook on a polled dataset as a notice only: it asks the source for the record named and stores what the source says now, whatever the webhook carried.

#### Scenario: A late webhook doesn't bring back an old status

```gherkin
Given a dataset of orders polled from the shop, which also takes the shop's webhook, delivered to the route "warehouse"
And the shop's system has order 1001 as "shipped"
When the shop's webhook arrives late, with order 1001 as "paid"
Then the warehouse holds order 1001, status "shipped"
```

### Requirement: Polls go on while a full comparison runs
The system SHALL keep polling a dataset on its schedule while its full comparison runs.

#### Scenario: Order 1001 arrives while the night's comparison is still reading

```gherkin
Given a dataset of orders polled from the shop every minute, and compared in full every night, delivered to the route "warehouse"
And the night's full comparison is still reading
When the shop's system changes order 1001 to "shipped"
Then within two minutes the warehouse holds order 1001, status "shipped"
And the comparison still runs to its end
```

### Requirement: The full comparison's schedule can be changed
The system SHALL take the full comparison's schedule from the code, let an operator set another or switch it off, and go back to the code's schedule when the operator clears theirs. The dataset's page says which schedule is in force and where it comes from.

#### Scenario: The operator moves the night's comparison to 3 o'clock

```gherkin
Given a dataset of orders polled from the shop, compared in full every night at 2 o'clock as the code says
When the user sets the dataset's full comparison schedule to 3 o'clock every night
Then the dataset's page shows the full comparison every night at 3 o'clock, set by an operator
And when the user clears it, the page shows it every night at 2 o'clock, from the code
```

#### Scenario: The operator switches the comparison off

```gherkin
Given a dataset of orders polled from the shop, compared in full every night at 2 o'clock as the code says
When the user switches the dataset's full comparison off
Then the dataset's page shows the full comparison as off
And no full comparison starts, while the polls go on
```

### Requirement: A dataset split into slices is read once
The system SHALL read a polled dataset split by a field, a day, a month or a spread of its keys in one read of its source, and put each record into its slice. Each slice is then stored and delivered on its own.

#### Scenario: Orders of two shops come from one read

```gherkin
Given a dataset of orders polled from the shop, split by the shop the order belongs to
And the shop's system has order 1001 of shop 1 and order 1002 of shop 2
When the poll runs
Then the shop's system was asked for the orders once
And the slice of shop 1 holds order 1001, and the slice of shop 2 holds order 1002
```

#### Scenario: A full comparison of a pushed dataset lists the orders once

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can list in full, spread over four slices by their keys
When its full comparison runs
Then the shop's system was asked for the list of orders once
And each order is held in its slice
```

### Requirement: A record that moves to another slice arrives newest last
The system SHALL send a record that moved to another slice from its new slice only once what was still being sent from its old slice has ended, so an older version never lands last.

#### Scenario: Order 1001 moves from shop 1 to shop 2 while its old version is still being sent

```gherkin
Given a dataset of orders polled from the shop, split by the shop the order belongs to, delivered to the route "warehouse"
And order 1001 of shop 1, status "paid", is still being sent to the warehouse, which is slow to answer
When order 1001 moves to shop 2, status "shipped", and the poll runs
Then the warehouse ends holding order 1001 of shop 2, status "shipped"
```
