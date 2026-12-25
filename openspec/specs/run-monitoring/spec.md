# run-monitoring Specification

## Purpose
A signed-in user sees, from the dashboard, what ran, what is running and why something failed,
without the command line. A run is one go of a flow, for example the 09:00 run of the flow
"orders"; it is done by tasks of four kinds: a plan task decides what to read, read tasks read
from the source, seal tasks keep what was read as a new version, and deliver tasks send it on. Each
try of a task is an attempt. Everything shown comes from the product's own stored data, and a user
sees only their own tenant's (an organisation's own space in the product). Covers R7.1 (a first
cut: failures, workers and waiting work), R7.4, R7.15 and R7.21.

## Requirements

### Requirement: The overview shows what needs attention
The system SHALL show, on the overview, how many runs failed in the last 24 hours, how many workers are alive of all, and how many tasks wait to run, with the runs that failed lately, each leading to its run.

#### Scenario: The overview counts one failed run, one worker and the waiting work

```gherkin
Given the flow "orders" has a run that failed an hour ago and one that failed two days ago
And one worker is alive
And 3 read tasks wait to run
When the user opens the overview
Then the overview shows 1 run failed in the last 24 hours
And it shows 1 worker alive of 1
And it shows 3 tasks waiting, all of them reads
```

#### Scenario: A run that failed lately opens from the overview

```gherkin
Given the flow "orders" has a run that failed an hour ago
When the user opens that run from the overview's list of runs that failed lately
Then the user sees that run, failed
```

### Requirement: The runs, newest first
The system SHALL list the runs newest first, a page at a time, with each run's flow, when it started, how it was started, its state, how long it took and how many of its tasks are done and failed. The list can be narrowed to one flow and one state.

#### Scenario: Older runs come a page at a time

```gherkin
Given the flow "orders" has 30 runs
When the user opens the runs
Then the user sees the newest 25 runs, newest first
And going on to older runs shows the other 5, none of them twice
```

#### Scenario: The runs narrow to one flow's failed runs

```gherkin
Given the flow "orders" has a run that succeeded and one that failed
And the flow "returns" has a run that failed
When the user narrows the runs to the flow "orders" and the state failed
Then the user sees only the failed run of "orders"
```

### Requirement: A run shows its tasks by kind
The system SHALL show a run with its state, how it was started, how long it took and the version of the code it ran, and its tasks grouped plan, read, seal, deliver, each with its state, tries, records and error. A plan task that succeeded at its first try is one line; one that failed or was retried keeps its row, with why.

#### Scenario: A retried read keeps its row with why

```gherkin
Given a run of "orders" whose plan succeeded at its first try and whose read was retried once, after "the source timed out"
When the user opens the run
Then the plan task shows as one line saying it planned the run
And the read task shows 2 tries and why it was retried: "the source timed out"
```

### Requirement: A task shows its attempts, its records and its log
The system SHALL show a task with every attempt, when it started, how long it took, how it ended and its error; the keys of the records it read or wrote, a page at a time, never their values; and the lines its own code logged.

#### Scenario: A task shows both attempts and its error

```gherkin
Given a run of "orders" whose read was retried once, after "the source timed out", and then succeeded
When the user opens the read task
Then the user sees 2 attempts: the first retried with "the source timed out", the second done
```

#### Scenario: A task's record keys come a page at a time

```gherkin
Given a run of "orders" whose read read 60 records, keyed "order-01" to "order-60"
When the user opens the read task
Then the user sees the keys "order-01" to "order-50"
And going on shows "order-51" to "order-60"
And no record's values are shown
```

#### Scenario: A task shows the lines its code logged

```gherkin
Given a run of "orders" whose read logged "reading page 1" and then "reading page 2"
When the user opens the read task
Then the user sees its log: "reading page 1", then "reading page 2"
```

### Requirement: A run's whole log on one page
The system SHALL show every line the run's tasks logged, in the order written, each naming its task and the partition or route it worked on and leading to that task. The log can be narrowed to warnings and errors, and comes a page at a time.

#### Scenario: The whole log names each line's task

```gherkin
Given a run of "orders" whose read logged "reading page 1" and whose delivery to "warehouse" logged "sent 60 orders"
When the user opens the run's log
Then the user sees "reading page 1" from the read, then "sent 60 orders" from the delivery to "warehouse"
And each line leads to its task
```

#### Scenario: Only warnings and errors

```gherkin
Given a run of "orders" whose read logged "reading page 1" and the warning "page 2 was slow"
When the user narrows the run's log to warnings and errors
Then the user sees "page 2 was slow" and not "reading page 1"
```

#### Scenario: A long log opens quickly

```gherkin
Given a run of "orders" whose read logged 5,000 lines
When the user opens the run's log
Then the first page shows within 2 seconds
And going on shows the next lines, none of them twice
```

### Requirement: A secret never shows in a log
The system SHALL mask, in every log line it keeps, the value of any secret the task was given.

#### Scenario: An API key in a log line is masked

```gherkin
Given a run of "orders" whose read, given the API key "k3y-0f-the-erp", logged "calling with k3y-0f-the-erp"
When the user opens the read task
Then its log line does not show "k3y-0f-the-erp"
And it shows the key as masked
```

### Requirement: Only the user's own tenant
The system SHALL show a user only their own tenant's runs, tasks and log lines; another tenant's answers that the page was not found, even when its address is typed.

#### Scenario: Another tenant's run is not found

```gherkin
Given another tenant has a run of its own
When the user types the address of that run
Then the user is told the page was not found
And that run is not in the user's list of runs
```

### Requirement: Reload without sending twice
The system SHALL let the user reload a page's changing part by hand, and SHALL send one request when the user presses a button twice quickly, showing the button busy until the first answer.

#### Scenario: Reload shows a run's new state

```gherkin
Given the user has a run of "orders" open while it runs
And the run then succeeds
When the user reloads the run
Then the user sees the run succeeded
```

#### Scenario: A double click sends one request

```gherkin
Given the user has the runs open
When the user double-clicks the reload button
Then the server gets one request
And the button shows it is busy until the answer comes
```

### Requirement: Run now from the runs of one flow
The system SHALL let an operator start a run by hand of a flow from the Runs page narrowed to that flow, a full read with the settings in force; a reason is asked for only in a protected environment.

#### Scenario: Run now queues a run started by hand

```gherkin
Given the flow "shop-flows.prices" has been recorded
And an operator is signed in to the dashboard
When the operator presses Run now on the runs of "shop-flows.prices"
Then the runs of "shop-flows.prices" show a new queued run, started by hand
And the audit log records the run started by the operator
```

#### Scenario: A double click on Run now starts one run

```gherkin
Given the flow "shop-flows.prices" has been recorded
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks Run now on the runs of "shop-flows.prices"
Then the server receives one start
And the runs of "shop-flows.prices" show one run started by hand
```

### Requirement: Cancel a run from its page
The system SHALL let an operator cancel a queued or running run from its page, at the version the page read, with its plan, read and seal tasks; a run changed since is refused as changed by someone else, and a reason is asked for only in a protected environment.

#### Scenario: Cancelling a running run

```gherkin
Given a run of "shop-flows.prices" is running
And an operator is signed in to the dashboard
When the operator cancels the run on its page
Then the run's page shows it cancelled
```

#### Scenario: In a protected environment a cancel needs a reason

```gherkin
Given the server runs as a protected environment
And a run of "shop-flows.prices" is running
And an operator is signed in to the dashboard
When the operator cancels the run on its page, giving no reason
Then the page says a reason is needed in this environment
And the run's page shows it running
```

### Requirement: Retry a failed task from its page
The system SHALL let an operator retry, from its page, a failed task that a retry can queue again (a deliver task, or a seal task of a day's run still open), at the version the page read, through the same service as `fcon retry`.

#### Scenario: Retrying a failed deliver task

```gherkin
Given a deliver task of "shop-flows.prices" has failed
And an operator is signed in to the dashboard
When the operator retries the task on its page
Then the task's page shows it queued
```

#### Scenario: A retry of a task changed since it was read is refused

```gherkin
Given a deliver task of "shop-flows.prices" has failed
And two operators have the task's page open
And the first retries it
When the second retries it
Then the second's page says someone else changed the task since it was read
```

### Requirement: The run actions are an operator's
The system SHALL show Run now, Cancel run and Retry only to an operator or an administrator, and refuse them to a viewer.

#### Scenario: A viewer sees no action and a viewer's cancel is refused

```gherkin
Given a run of "shop-flows.prices" is running
And a viewer is signed in to the dashboard
When the viewer opens the run's page
Then the page shows no Cancel run
And a cancel the viewer sends is refused
```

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
