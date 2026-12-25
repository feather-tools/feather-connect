# Run Monitoring

## ADDED Requirements

### Requirement: The flow picture shows how the data goes
The system SHALL draw each flow from its sources through its datasets and routes to its destinations, each leading to its page for those who may open it.

#### Scenario: The orders drawn from the shop to the warehouse

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the warehouse refuses order 1003, saying "unknown product"
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator opens the flow picture
Then it draws the orders going by the route "warehouse" to the warehouse, with 1 record set aside
And the route "warehouse" opens from the picture
```

### Requirement: Record counts over a chosen period
The system SHALL count, for each flow, dataset and route over a chosen period, the records received as new, changed, deleted and unchanged, and those applied, already current, refused, still set aside and waiting. A record counts on the day it was read.

#### Scenario: Today's orders counted

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the warehouse refuses order 1003, saying "unknown product"
And the user has delivered to the warehouse
And a viewer is signed in to the dashboard
When the viewer opens today's record counts
Then they count 3 new orders received
And on the route "warehouse" they count 2 applied and 1 refused, still set aside
```

#### Scenario: Orders count on the day they were read, not ordered

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And a viewer is signed in to the dashboard
When the viewer opens the record counts of 18 Oct 2026
Then they count no orders received
```

### Requirement: Search from any page
The system SHALL find, from any page, the flows, datasets, routes and connections whose name holds the words searched for, and the records whose key is exactly those words, showing only what the user may open.

#### Scenario: An order found by its number

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And a viewer is signed in to the dashboard
When the viewer searches for "1002"
Then the search finds order 1002, and leads to its history
```

#### Scenario: A viewer's search leaves out the routes

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And a viewer is signed in to the dashboard
When the viewer searches for "ware"
Then the search finds no route
```

### Requirement: A view's address keeps its filters
The system SHALL put what a view is narrowed to in its address, so that opening the address shows the same view.

#### Scenario: A day's counts shared

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And a viewer is signed in to the dashboard
And the viewer has opened the record counts of 18 Oct 2026
When the viewer opens the same address again
Then it shows the record counts of 18 Oct 2026
```
