# Events and Readiness

## ADDED Requirements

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
The system SHALL read every record of a pushed dataset on its flow's schedule when its source can list them all, so a record whose event was lost is delivered and a record the source no longer has is deleted.

#### Scenario: An order whose event was lost reaches the warehouse

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can list in full, delivered to the route "warehouse"
And the shop's system holds order 1001, status "paid", whose event was lost
When the orders' scheduled comparison runs
Then within 60 seconds the warehouse holds order 1001, status "paid"
```

#### Scenario: An order the shop no longer lists is deleted

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can list in full, delivered to the route "warehouse"
And the warehouse holds order 1001, which the shop's system no longer has
When the orders' scheduled comparison runs
Then within 60 seconds order 1001 is deleted at the warehouse
```
