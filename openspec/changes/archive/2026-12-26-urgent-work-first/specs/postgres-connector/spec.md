# postgres-connector

## ADDED Requirements

### Requirement: A row is read again by its key
The system SHALL read the current row of a record from its table when an event only names the record, and delete the record when the table no longer has that row.

#### Scenario: Order 1002 is read as it is now

```gherkin
Given the dataset "orders" is told of changes by events that only name the order, and reads each from the shop's table "orders"
And the shop's table "orders" holds order 1002 with the total 60
When an event names order 1002
Then the dataset "orders" comes to hold order 1002 with the total 60
```

#### Scenario: Order 1002 is no longer in the table

```gherkin
Given the dataset "orders" is told of changes by events that only name the order, and reads each from the shop's table "orders"
And the dataset "orders" holds order 1002, which was then removed from the shop's table
When an event names order 1002
Then order 1002 comes to be deleted from the dataset "orders"
```
