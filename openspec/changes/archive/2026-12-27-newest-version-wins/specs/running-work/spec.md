# Running Work

## ADDED Requirements

### Requirement: Only the source's own answer deletes a record
The system SHALL ask the source for each record a full read lacked, by its key, and delete only those the source says it doesn't have.

#### Scenario: An order cancelled at the source is deleted

```gherkin
Given a dataset of orders read in full, whose source can fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source no longer has order 1003
When a run of the orders ends
Then the source was asked for order 1003 by its key
And within 30 seconds the warehouse holds orders 1001 and 1002 only
```

#### Scenario: An order the list left out is kept

```gherkin
Given a dataset of orders read in full, whose source can fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source's list leaves out order 1003, which it still has
When a run of the orders ends
Then the run succeeds
And the warehouse still holds orders 1001, 1002 and 1003
```

### Requirement: An incomplete list fails the read
The system SHALL fail a full read, keeping nothing of it, when more than 50 of the first 100 answers about records it lacked say they are still at the source, and say what to do. A record the source gives no answer for is not counted.

#### Scenario: The source gives a third of its orders

```gherkin
Given a dataset of orders read in full, whose source can fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds 300 orders
And the source's list leaves out 200 of them, which it still has
When a run of the orders ends
Then the run fails, saying the source's list is incomplete and to look at the source before the next run
And the source was asked for 100 orders by their keys
And the warehouse still holds 300 orders
```

### Requirement: Checking deletes keeps to the call budget and goes on where it stopped
The system SHALL keep the checks of a full read within the source's call budget, and go on from the last record checked after a wait or a stop.

#### Scenario: 250 cancelled orders and a budget of 2 calls a minute

```gherkin
Given a dataset of orders read in full, whose source fetches all the orders it is asked for in one call, within a budget of 2 calls a minute
And the warehouse holds 1,000 orders, of which the source no longer has 250
When a run of the orders ends
Then each of the 250 orders was asked for once
And within 30 seconds the warehouse holds 750 orders
```

### Requirement: A record the source gives no answer for is kept
The system SHALL keep a record a full read lacked when the source still fails to answer for it after the last try, say in the log how many, and deliver the rest of the read.

#### Scenario: The source always fails on order 1002

```gherkin
Given a dataset of orders read in full, whose source can fetch 1 order a call, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source's list leaves out orders 1002 and 1003, fails when asked for order 1002, and no longer has order 1003
When a run of the orders ends
Then the run succeeds
And within 30 seconds the warehouse holds orders 1001 and 1002 only
And the read's log says 1 record was missing and could not be checked
```

### Requirement: A source that can't fetch one record deletes nothing
The system SHALL keep every record a full read lacked when its source can't fetch one by its key, and say in the log how many.

#### Scenario: The missing order is kept and counted

```gherkin
Given a dataset of orders read in full, whose source can't fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source no longer has order 1003
When a run of the orders ends
Then the run succeeds
And the warehouse still holds orders 1001, 1002 and 1003
And the read's log says 1 record was missing and not deleted, as the source can't fetch by key
```

### Requirement: A killed read doesn't hold its slice for good
The system SHALL let a developer's next read of a slice go on once one that was killed has been silent for five minutes.

#### Scenario: The orders are read after a killed command

```gherkin
Given a dataset of orders that no flow reads
And a developer's read of a file into the orders was killed part way, more than five minutes ago
When the developer reads the file into the orders again
Then the read succeeds
And nothing of the killed read is kept
```
