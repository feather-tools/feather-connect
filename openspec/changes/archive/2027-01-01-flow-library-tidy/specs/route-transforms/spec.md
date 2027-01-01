# route-transforms

## MODIFIED Requirements

### Requirement: A deleted record reaches each route through its transform
The system SHALL show a route's transform a deleted record as it was last stored, so it can turn the delete into the destination's own key.

#### Scenario: The CRM deletes by its own customer key

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 of customer 7 from memory, read whole each time, sent to the destination "crm"
And the route "crm" sends each order under the key "7-1001", made from its customer and number
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then "crm" received a delete of "7-1001"
```

### Requirement: Deleting a split record deletes every piece
The system SHALL delete every piece a deleted record was split into, each with its own id at the destination.

#### Scenario: Deleting an order deletes all its lines

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, read whole each time, sent to the destination "ledger"
And the route "ledger" splits each order into one line per item
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then "ledger" received a delete of the lines "1001 pen" and "1001 ink"
```

### Requirement: A route can leave out deletes
The system SHALL send no delete to a route whose transform leaves the delete out, not even of a split record's pieces.

#### Scenario: A ledger that keeps history gets no delete

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, read whole each time, sent to the destination "ledger"
And the route "ledger" splits each order into one line per item, and leaves out every delete
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then "ledger" received nothing
```

### Requirement: A delete cannot be split
The system SHALL fail the delivery, saying a delete cannot be split, when a route's transform turns a delete into several pieces.

#### Scenario: Splitting a delete fails the delivery

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, read whole each time, sent to the destination "ledger"
And the route "ledger" splits every order into one line per item, deletes included
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then the delivery to "ledger" failed, because "a delete cannot be split"
```
