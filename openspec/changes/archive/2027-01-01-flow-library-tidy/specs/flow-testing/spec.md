# flow-testing

## MODIFIED Requirements

### Requirement: A second run sends only what changed
The system SHALL remember what a test's earlier runs read, so a later run sends only the records that changed, and a delete for a record gone from the source.

#### Scenario: Only the changed order is sent again

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, sent to the destination "dw"
And the test has run the flow once
When the total of order 1002 changes and the test runs the flow again
Then "dw" received order 1002 only
```

#### Scenario: An order gone from the source is deleted at the warehouse

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 and 1002 from memory, read whole each time, sent to the destination "dw"
And the test has run the flow once
When order 1002 is gone from the source and the test runs the flow again
Then "dw" received a delete of order 1002
```

## REMOVED Requirements

### Requirement: Too many deletes wait for approval
**Reason**: A dataset's share of deletes (`Full(delete_cap=...)`) was kept only by the in-memory engine; the hub never did. A route's approval rules and its mass-delete limit hold deletes, on the hub and in a test alike (the owner, 29-Dec-2026, #209 candidate 4).
**Migration**: Give the route an approval rule, or a mass-delete limit, for the deletes that should wait.
