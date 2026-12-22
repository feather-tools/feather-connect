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
