# Events and Readiness

## ADDED Requirements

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

## MODIFIED Requirements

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
