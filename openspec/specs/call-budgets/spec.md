# call-budgets Specification

## Purpose
Most systems limit how often they may be called: so many calls a second, so many a day. A
*budget* is a named limit of that kind, which every flow and route calling the system shares.
The developer names the budget in the code, on a dataset (for its reads) or on a route (for its
deliveries); every call the package makes through the product's own way of calling web APIs
then counts against it, refused and repeated calls included. The operator sets, for each
environment, the budget's limits: calls a second, a minute, an hour or a day, any of them
together, and a *reserved share*, the part of each limit kept for high-priority work. A flow or
route is normal priority unless its code or an operator makes it high priority. A *window* is
one of a limit's spans: this second, this minute, today, counted by the product's clock in UTC.
However many workers run, a budget's limits are never passed. Work that reaches a limit waits,
shown with the budget and the time its window frees, and carries on from where it stopped.
Covers R6.5, R6.12, R13.10, HC-07 and HC-08.

## Requirements

### Requirement: An operator sets a budget's limits
The system SHALL let an operator set, per environment, a budget's calls per second, minute, hour and day and its reserved share, and show each budget with the calls its windows have used. A change is recorded, and needs a reason, the way a change to a setting is.

#### Scenario: "shop-api" allows 100 calls a day

```gherkin
Given the dataset "orders" reads through the budget "shop-api"
When the operator sets "shop-api" to 100 calls a day, keeping 20% for high-priority work, giving the reason "the shop's plan allows 100"
Then the list of budgets shows "shop-api" with 100 calls a day, 20% reserved and 0 used today
And the audit log records the change, by the operator, with the reason "the shop's plan allows 100"
```

### Requirement: Calls are counted even when nothing limits them
The system SHALL count every call made through a budget, and hold back no work whose budget has no limits set.

#### Scenario: A read of 50 calls through a budget with no limits

```gherkin
Given "shop-api" has no limits set
When the read of "orders" runs, making 50 calls
Then the read ends done
And the list of budgets shows "shop-api" with 50 used today
```

### Requirement: A budget's limits are never passed
The system SHALL keep every flow, route and worker calling through one budget within each of its limits together.

#### Scenario: Two reads on two workers share a limit of 20 a day

```gherkin
Given "shop-api" allows 20 calls a day
And the dataset "orders" and the dataset "returns" both read through "shop-api", 15 calls each
When two workers read both datasets at once
Then the shop has answered 20 calls today, not one more
And every read still short of its calls is waiting for "shop-api" until 00:00 UTC
```

#### Scenario: A limit a second and a limit a day hold together

```gherkin
Given "shop-api" allows 3 calls a second and 5 a day
When the read of "orders" runs, needing 6 calls
Then the shop has answered 5 calls today, never more than 3 in one second
And the read is waiting for "shop-api" until 00:00 UTC
```

### Requirement: High-priority work keeps its share
The system SHALL let only high-priority work use a budget's reserved share; other work stops short of it.

#### Scenario: The urgent read gets its share while the delivery waits

```gherkin
Given "shop-api" allows 10 calls a day, keeping 30% for high-priority work
And the route "stock" writes through "shop-api" at normal priority, 20 calls a delivery
And the flow reading "orders" is high priority, 3 calls a read through "shop-api"
When the delivery to "stock" runs and, once it is waiting, the read of "orders" is started
Then the delivery to "stock" made 7 calls and is waiting for "shop-api" until 00:00 UTC
And the read of "orders" ends done, having made 3 calls
```

### Requirement: Reaching a limit is a visible wait
The system SHALL show work that reaches a budget's limit as waiting for that budget until its window frees, never failed and spending none of its tries.

#### Scenario: A read waits for "shop-api" until 00:00 UTC

```gherkin
Given "shop-api" allows 100 calls a day and 100 have been used today
When the read of "orders" is started
Then the run's page shows the read waiting for budget "shop-api" until 00:00 UTC
And the read has spent none of its tries
```

### Requirement: Raising a limit releases waiting work
The system SHALL start work waiting for a budget again as soon as an operator raises or clears its limits.

#### Scenario: The waiting read runs once the limit is raised

```gherkin
Given the read of "orders" is waiting for "shop-api", which allows 100 calls a day, all used
When the operator sets "shop-api" to 200 calls a day
Then the read of "orders" runs again and ends done
```

### Requirement: Waiting work carries on where it stopped
The system SHALL resume a read that waited part-way from the place it had reached, and a delivery that waited part-way without sending anything twice.

#### Scenario: A read of 3 pages reads each page once

```gherkin
Given "shop-api" allows 4 calls a second
And the dataset "orders" reads 3 pages of orders, one call a page and two calls for each page's details
When the read of "orders" runs
Then the shop is called 9 times in all, never more than 4 in one second
And the read ends done, with each page's orders read once
```

#### Scenario: A delivery that waited sends each stock change once

```gherkin
Given "shop-api" allows 4 calls a second
And the route "stock" writes 6 stock changes through "shop-api", one call each
When the delivery to "stock" runs
Then the delivery ends done
And the shop received each of the 6 stock changes once, never more than 4 in one second
```

### Requirement: A batch bigger than a window is cut to fit
The system SHALL cut a delivery's batch, and an event seal's fetch, to the calls the budget's smallest window allows at the work's priority after the reserved share, keeping the order, so each part can finish in one window; and SHALL say in the delivery's log why it was cut and how far it has got. A batch that fits is not cut (the owner, 23-Dec-2026).

#### Scenario: 6 stock changes through 2 calls a second go in 3 blocks, each change once

```gherkin
Given "shop-api" allows 2 calls a second
And the route "stock" writes 6 stock changes through "shop-api", one call each
When the delivery to "stock" runs
Then the delivery ends done
And the shop received each of the 6 stock changes once, never more than 2 in one second
And the delivery's log says it was split to fit budget "shop-api": 2 calls per second, in 3 blocks
```

### Requirement: Only work that could never finish fails at once
The system SHALL fail work at its first try, naming the budget, only when it could never finish: when one call counts as more calls than the budget's shortest window allows at the work's priority. Work that needs more calls than a window allows waits for the next window and carries on where it stopped (the owner, 23-Dec-2026).

#### Scenario: A read needing more calls than a day allows waits instead of failing

```gherkin
Given "shop-api" allows 2 calls a day
When the read of "orders" runs, needing 3 calls
Then the read is waiting for "shop-api" until 00:00 UTC
And the read has spent none of its tries
```

#### Scenario: One call counted as 20 against 10 a second fails at once

```gherkin
Given "shop-api" allows 10 calls a second
And the source of "orders" makes one call it counts as 20 calls
When the read of "orders" is started
Then the read fails at its first try, saying one call counts as 20 and "shop-api" allows 10 a second
And the shop was not called
```

### Requirement: A budget's use on a page
The system SHALL show anyone signed in each budget with its connection, its limits, the calls used and the work waiting for it.

#### Scenario: The shop's budget is used up

```gherkin
Given the read of "orders" is waiting for "shop-api", which allows 100 calls a day, all used
And a viewer is signed in to the dashboard
When the viewer opens the budgets page
Then it shows "shop-api" with 100 of 100 calls a day used, and 1 task waiting for it
```

### Requirement: Urgent work keeps a share of the source's calls
The system SHALL keep a tenth of a budget's calls out of reach of scheduled reads, and a tenth out of reach of events and syncs by hand, when a dataset reading through that budget can read a single record by its key, so neither can use up the other's calls.

#### Scenario: Order 1001's event is read while a long read waits

```gherkin
Given "shop-api" allows 20 calls a day
And the dataset "arrivals" is told of changes by events that only name the order, and reads each through "shop-api"
And the read of "orders" needs 30 calls through "shop-api", and is waiting for it after 18 calls
When an event names order 1001 of "arrivals"
Then the dataset "arrivals" comes to hold order 1001
And the shop has answered 19 calls today
```
