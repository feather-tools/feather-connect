# Deliveries

## MODIFIED Requirements

### Requirement: Skip a delivery
The system SHALL let an operator skip a waiting or failed delivery with a reason, so the slice's later versions go on; a skipped failed delivery's slice is sent to the route as it stood at that version. The audit log keeps who skipped it and why.

#### Scenario: A failed delivery skipped

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
When the warehouse takes that slice again, and the user skips the delivery of version 1, saying "sent by hand", and delivers to the warehouse
Then the delivery of version 1 is skipped, saying "sent by hand"
And the warehouse holds orders 1001, 1002 and 1003
```

### Requirement: Supersede a failed delivery
The system SHALL let an operator, or the route itself when its setting says so, supersede a failed delivery by a later version that holds the whole slice, and refuse a later version that holds only changes. An operator always says why, and the audit log keeps who did it.

#### Scenario: A failed delivery superseded by a complete read

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read that slice in full, and it returns orders 1001 and 1002 only
When the warehouse is back, and the user supersedes the failed delivery of version 1 by version 2, and delivers to the warehouse
Then the delivery of version 1 is superseded by version 2
And the warehouse holds orders 1001 and 1002 only
```

#### Scenario: A version of changes only cannot supersede

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read the same three orders again, with order 1002's amount changed
When the user supersedes the failed delivery of version 1 by version 2
Then the command fails, saying version 2 holds only changes
```
