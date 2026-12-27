# HTTP Connector

## ADDED Requirements

### Requirement: A record a whole list no longer gives is asked for by its path
The system SHALL, for a list read whole whose flow gives the path of one record, ask that path for each record the list no longer gives, delete it only when the API answers "not found", and keep one the path still finds.

#### Scenario: Order 1002 is not found by its path and is deleted, order 1003 is found and kept

```gherkin
Given the dataset "orders" reads the whole list, fetches one at "/orders/" and its id, and holds the orders 1001, 1002 and 1003
And the shop's API answers order 1002 with "not found"
And the shop's list no longer gives order 1003, though its path still finds it
When the flow reads it
Then the shop's API was asked for the orders 1002 and 1003 by their path
And the dataset "orders" no longer holds order 1002
And the dataset "orders" still holds order 1003
```
