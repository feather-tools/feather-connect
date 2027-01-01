# deliveries

## MODIFIED Requirements

### Requirement: A slice's versions go in order
The system SHALL start a slice's delivery on a route only once every earlier delivery of that slice on that route is done, and show which one it waits behind; other slices and routes go on. The next one goes as soon as the one in front of it is done, not a minute later.

#### Scenario: A later version waits behind a failed one

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has read order 1004 of shop 12, ordered on 19 Oct 2026
And the user has read the same three orders of 18 Oct again, with order 1002's amount changed
When the user delivers to the warehouse
Then the delivery of version 1 of "Shop 12 · 18 Oct 2026" is failed
And the delivery of version 2 of "Shop 12 · 18 Oct 2026" is waiting behind version 1
And the delivery of version 1 of "Shop 12 · 19 Oct 2026" is applied
```
