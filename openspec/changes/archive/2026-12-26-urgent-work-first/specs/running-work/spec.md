# running-work

## ADDED Requirements

### Requirement: Urgent work goes first
The system SHALL run a flow's waiting work in this order: what an operator asked for by hand, what a webhook or another event brought, the scheduled reads, and last the full comparison. Work already running is never stopped for it, and work further back still gets its turn.

#### Scenario: Order 1001's event passes a waiting comparison

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can list in full, delivered to the route "warehouse"
And a full comparison of the orders is waiting, and after it came the event of order 1001, status "paid"
When a worker that runs one piece of work at a time starts
Then order 1001 reaches the warehouse before the comparison reads any order
And the comparison still runs to its end
```
