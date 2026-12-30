# deliveries

## ADDED Requirements

### Requirement: Skip a delivery on its page
The system SHALL let an operator skip a waiting, held or failed delivery from its page, always saying why; the audit log keeps who skipped it and why. A delivery being tried again is skipped only between its tries, never while a try is sending; the operator is warned that the destination may already hold part of what an earlier try sent, and the skip says so.

#### Scenario: The failed delivery of shop 12 skipped on its page

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator skips the delivery of version 1 on its page without a reason
Then the operator is asked for a reason
When the operator skips the delivery of version 1 on its page, saying "sent by hand"
Then the page of the delivery shows it skipped, saying "sent by hand"
```

#### Scenario: The delivery of shop 12 skipped between its tries

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse asks to be tried again, once
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator skips the delivery of version 1 on its page, saying "sent by hand"
Then the page of the delivery shows it skipped, saying "sent by hand (an earlier try may have sent part of it)"
```

### Requirement: Supersede a failed delivery on its page
The system SHALL let an operator supersede a failed delivery from its page by a later delivery of its slice that holds the whole slice, always saying why.

#### Scenario: Version 1 superseded by the complete read on its page

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse is down
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And the user has read that slice in full, and it returns orders 1001 and 1002 only
And an operator is signed in to the dashboard
When the operator supersedes the delivery of version 1 by version 2 on its page, saying "the full read holds it"
Then the page of the delivery shows it superseded by version 2
```

### Requirement: A delivery being tried again says when it tries next
The system SHALL show a delivery whose last try failed with an error worth trying again, and that has tries left, as being tried again: which try it was, the error, and when it tries next when that is known.

#### Scenario: The warehouse asked to be tried again

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse asks to be tried again, once
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the delivery of version 1 from the page of the route "warehouse"
Then the page of the delivery shows it retrying after try 1, saying the warehouse asks to be tried again
```

## MODIFIED Requirements

### Requirement: A route's failed deliveries are grouped by their error
The system SHALL list a route's deliveries newest first, a page at a time, and group the failed ones, and those being tried again, by what went wrong, counting each apart.

#### Scenario: The deliveries that failed while the warehouse was down

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001 and 1002 of shop 12, ordered on 18 Oct 2026
And the user has read order 2001 of shop 13, ordered on 18 Oct 2026
And the warehouse is down
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the page of the route "warehouse"
Then it groups 2 failed deliveries under one error, saying the warehouse could not be reached
And choosing that error lists those 2 deliveries
```

#### Scenario: A delivery being tried again is counted apart

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse asks to be tried again, once
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the page of the route "warehouse"
Then it groups 1 delivery being tried again under one error, saying the warehouse asks to be tried again
```
