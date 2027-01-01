# deliveries

## ADDED Requirements

### Requirement: A set-aside record the route already has is closed
The system SHALL close a record set aside on a route as already delivered once the route has taken that record at the same version, and SHALL close it so, sending nothing, when an operator sends it again then; a record sent again that the route sends nothing for is closed too, never left being sent again.

#### Scenario: A set-aside order the warehouse got since is closed as already delivered

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the warehouse now takes order 1003
When the user replays version 1 to the warehouse, saying "the product list was fixed", and delivers to the warehouse
Then order 1003's set-aside record on the route "warehouse" is resolved, saying "already delivered"
```
