# Stored Data

## ADDED Requirements

### Requirement: A hand-run read is refused for data a flow reads
The system SHALL refuse a developer's read of a file into a dataset that any flow reads, and say to run the flow instead.

#### Scenario: The orders are read by a flow

```gherkin
Given a dataset of orders, read by the flow "orders-sync"
When the user reads a file of orders into it
Then the read is refused, and the user is told the flow "orders-sync" reads the orders and to run it instead
And nothing of it is kept
```
