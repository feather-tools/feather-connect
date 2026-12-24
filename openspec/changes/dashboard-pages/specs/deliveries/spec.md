# Deliveries

## ADDED Requirements

### Requirement: The Routes pages are an operator's
The system SHALL show the Routes pages only to an operator or anyone above, and refuse a viewer who opens or posts to one.

#### Scenario: A viewer is refused the Routes page

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And a viewer is signed in to the dashboard
When the viewer opens the Routes page
Then the viewer is refused the page
And a pause of the route "warehouse" the viewer sends is refused
```

### Requirement: The Routes page shows what each route has waiting, failed and set aside
The system SHALL list, on the Routes page, each route with its dataset and destination, whether it is on, off or paused, how much waits, is held, has failed or is set aside, and its last delivery.

#### Scenario: One order of the warehouse route is set aside

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the Routes page
Then it lists the route "warehouse", on, with 1 record set aside and its last delivery applied
```

### Requirement: An operator pauses, resumes and switches a route on its page
The system SHALL let an operator pause a route for a chosen time, resume it, and switch it off or on, on the route's page, after giving a reason where the environment needs one.

#### Scenario: The warehouse route paused for an hour, then resumed

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And an operator is signed in to the dashboard
When the operator pauses the route "warehouse" for 1 hour on its page
Then the page of the route shows it paused for an hour
When the operator resumes the route "warehouse" on its page
Then the page of the route shows it on
```

#### Scenario: A double click switches a route off once

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks the switch of the route "warehouse"
Then the route "warehouse" is off, changed once
```

### Requirement: A route's failed deliveries are grouped by their error
The system SHALL list a route's deliveries newest first, a page at a time, and group the failed ones by what went wrong.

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

### Requirement: A delivery's page shows what the destination answered
The system SHALL show a delivery's attempts, its counts and the destination's answer for each record, without what was sent.

#### Scenario: The answer for the refused order

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the delivery of version 1 from the page of the route "warehouse"
Then the page of the delivery shows 1 attempt, 2 applied and 1 refused
And it shows order 1003 refused, saying "unknown product"
```

### Requirement: Set-aside records sent again or dismissed on the pages
The system SHALL let an operator send a set-aside record again, or dismiss it with a reason, from the page of its route, giving a reason for sending again too where the environment needs one.

#### Scenario: Order 1003 sent again with a double click

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks sending order 1003 again on the page of the route "warehouse"
Then the page of the route shows order 1003 being sent again
And the route "warehouse" has 1 delivery more, waiting
```

#### Scenario: Order 1003 dismissed needs a reason

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse refuses order 1003, saying "unknown product"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator dismisses order 1003 on the page of the route "warehouse" without a reason
Then the operator is asked for a reason
When the operator dismisses order 1003 on the page of the route "warehouse", saying "test order"
Then the page of the route shows order 1003 dismissed, saying "test order"
```
