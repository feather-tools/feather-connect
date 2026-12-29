# running-work Specification

## Purpose
The operator runs the product's work on workers: processes that take the next piece of work a
flow needs, such as reading a dataset, run it and record how it ended. Capacity grows by starting
more workers, on one machine or several. A flow's code comes in a package, and each recorded
release of it is a package version, kept in the catalog: the product's list of what each package
declares. A worker runs each package version's code in a separate process of its own, its host,
so a package never reaches the product's database, its secrets or another package, and a package
that hangs or crashes is stopped without touching any other. Each kind of work has a time limit,
set by the operator. Until packages are installed by the product, a worker is started with the
folders of the packages it should run.

## Requirements

### Requirement: Workers are seen at work
The system SHALL show the operator each running worker: the code version it runs, the package versions it hosts, and when it was last heard from. A worker silent for half a minute is shown as gone.

#### Scenario: A started worker is listed

```gherkin
Given the package "orders" version "1.0" is in the catalog
When the operator starts a worker for the package "orders"
Then the list of workers shows one worker hosting "orders" version "1.0"
And it was last heard from within the last half minute
```

#### Scenario: A killed worker is shown as gone

```gherkin
Given a worker for the package "orders" is running
When the worker's process is killed without warning
Then half a minute later the list of workers shows that worker as gone
```

### Requirement: Only matching code is hosted
The system SHALL refuse to start a worker for a package folder whose code differs from the version recorded in the catalog, saying which package differs and what to do.

#### Scenario: Changed code is refused

```gherkin
Given the package "orders" version "1.0" is in the catalog
And the developer has changed the package's code without recording it
When the operator starts a worker for the package "orders"
Then the worker does not start
And it says the code of "orders" differs from version "1.0" in the catalog, and to record it first
```

### Requirement: Work waits for a worker that hosts its version
The system SHALL give each piece of work only to a worker hosting its package version, and SHALL show a version that waiting work needs and no worker hosts.

#### Scenario: Work for an unhosted version is pointed out

```gherkin
Given a read of the dataset "orders" is waiting to run on "orders" version "1.0"
And the only worker running hosts "orders" version "2.0"
When the operator looks at the list of workers
Then it says no worker hosts "orders" version "1.0"
And the read is still waiting
```

### Requirement: A dataset read runs on a worker
The system SHALL run a waiting read of a dataset on a worker hosting its package version, storing the records read, ready to be sealed, and the read's counts.

#### Scenario: A read is stored

```gherkin
Given the source of the dataset "orders" holds 3 orders
And a read of the dataset "orders" is waiting to run on "orders" version "1.0"
When the operator starts a worker for the package "orders"
Then the read ends done, having read 3 records
And the 3 records are stored, ready to be sealed
```

### Requirement: Each piece of work runs on its own version
The system SHALL run two versions of one package side by side, each piece of work on the version it was started with.

#### Scenario: Two versions read side by side

```gherkin
Given a worker hosts "orders" version "1.0" and "orders" version "2.0"
And a read of the dataset "orders" is waiting on version "1.0"
And a read of the dataset "returns" is waiting on version "2.0"
When the worker runs them
Then each read ends done, read by the code of its own version
```

### Requirement: A package's code is kept apart
The system SHALL run a package's code with no way to the product's database address or its secret key.

#### Scenario: The package finds no database address

```gherkin
Given the read of the dataset "orders" looks for the product's database address and secret key
When a worker runs the read
Then the read ends done, recording that it found neither
```

### Requirement: A hung package is stopped alone
The system SHALL stop a package whose work passes its time limit, try that work again later, and keep running other packages on the same worker.

#### Scenario: A hung read is stopped and the other package goes on

```gherkin
Given a worker hosts the packages "orders" and "invoices"
And the read of the dataset "orders" hangs
When the read passes its time limit
Then the read of "orders" is stopped, to be tried again later
And a read of the dataset "invoices" on the same worker ends done
```

### Requirement: Work that keeps crashing its package fails
The system SHALL fail a piece of work after its package crashed on it three times, saying so, and go on with other work.

#### Scenario: A read that crashes its package three times fails

```gherkin
Given the read of the dataset "orders" crashes its package every time
When the worker has tried it three times
Then the read is failed, saying its package crashed three times
And the worker goes on taking other work
```

### Requirement: A worker stops cleanly
The system SHALL let a worker asked to stop finish the work it is doing and take no more; a worker that stopped this way leaves the list of workers instead of showing as gone.

#### Scenario: Stopping mid-read

```gherkin
Given a worker is part way through a slow read of the dataset "orders"
And another read is waiting
When the operator asks the worker to stop
Then the read it was doing ends done
And the waiting read is still waiting
And the worker is no longer listed
```

### Requirement: A run goes from reading to delivering on workers
The system SHALL take a waiting run of a flow all the way on workers: plan what it reads, read it, seal what was read into a version, and send that version to each of the flow's routes. The run succeeds once its reading and sealing are done; its deliveries go on by themselves.

#### Scenario: A run's orders reach the warehouse

```gherkin
Given the source of the dataset "orders" holds 3 orders
And the flow "orders" sends the dataset "orders" to the route "warehouse"
And a run of the flow "orders" is waiting
When the operator starts a worker for the package "orders"
Then the run succeeds
And the dataset "orders" has version 1, with 3 records added
And the route "warehouse" received the 3 orders
```

### Requirement: A delivery's code is kept apart
The system SHALL run a destination's code with no way to the product's database address or its secret key, as it runs a source's.

#### Scenario: The destination finds no database address

```gherkin
Given the source of the dataset "orders" holds 3 orders
And the route "warehouse" looks for the product's database address and secret key
And a run of the flow "orders" is waiting
When the operator starts a worker for the package "orders"
Then the route "warehouse" received the 3 orders, recording that it found neither
```

### Requirement: A failing delivery fails alone
The system SHALL fail a delivery whose destination refuses it for good, saying why, without failing the run that read and sealed the version, or the flow's other routes.

#### Scenario: The warehouse refuses the version and the run still succeeds

```gherkin
Given the source of the dataset "orders" holds 3 orders
And the flow "orders" sends the dataset "orders" to the routes "warehouse" and "archive"
And the route "warehouse" refuses every block, saying "the warehouse is closed for stock-taking"
And a run of the flow "orders" is waiting
When the operator starts a worker for the package "orders"
Then the run succeeds
And the delivery of version 1 to "warehouse" fails, saying "the warehouse is closed for stock-taking"
And the route "archive" received the 3 orders
```

### Requirement: A run whose reading fails, fails
The system SHALL fail a run when its planning, a read or its seal fails, saying why, and send nothing from it.

#### Scenario: An empty read fails the run

```gherkin
Given the source of the dataset "orders" holds no orders
And the dataset "orders" may not be empty
And a run of the flow "orders" is waiting
When the operator starts a worker for the package "orders"
Then the run fails, saying the read of "orders" returned nothing
And the route "warehouse" received nothing
```

### Requirement: Waiting work is counted by kind
The system SHALL show the operator how much work of each kind (planning, reading, sealing, delivering) waits for a worker.

#### Scenario: A waiting run shows as planning to do

```gherkin
Given a run of the flow "orders" is waiting
And no worker is running
When the operator looks at the list of workers
Then it says 1 piece of planning waits, and no reading, sealing or delivering
```

### Requirement: A flow runs on its schedule
The system SHALL start a run of each flow that is switched on, at each time its schedule gives in its time zone, with no person starting it. A schedule is five cron fields, or a fixed interval of a minute or more. A local time that doesn't exist (the clocks go forward) runs at the next valid time; a local time that happens twice (the clocks go back) runs once. Each start makes one run, whatever happens to the servers.

#### Scenario: A flow on a schedule runs by itself

```gherkin
Given the source of the dataset "orders" holds 3 orders
And the flow "orders" runs on the schedule "* * * * *" and is switched on
And a worker for the package "orders" is running
When a minute passes
Then a run of the flow "orders" started by its schedule succeeds
And the dataset "orders" has version 1, with 3 records added
```

### Requirement: A start that does not run is recorded with its reason
The system SHALL record each start of a flow that it does not run as a skipped run, saying why: the flow is switched off, the flow is paused, or the flow's last run is still going and the flow says to skip. A pause with an end lifts by itself at that end.

#### Scenario Outline: A start is skipped, saying why

```gherkin
Given the flow "orders" runs on the schedule "* * * * *"
And <state>
When a minute passes
Then the list of runs shows a run of the flow "orders" started by its schedule, skipped, "<reason>"
And no run of the flow "orders" is waiting

Examples:
  | state                                               | reason            |
  | the flow "orders" is switched off                   | flow switched off |
  | the flow "orders" is switched on and paused for a day | paused          |
```

#### Scenario: A pause with an end lifts by itself

```gherkin
Given the flow "orders" runs on the schedule "* * * * *" and is switched on
And the flow "orders" is paused until a minute from now
When two minutes pass
Then the list of runs shows a start of the flow "orders" skipped, "paused", and a later start waiting to run
```

### Requirement: A start while the last run is going queues, is skipped or cancels it
The system SHALL decide a start of a flow whose last run is still waiting or running as the flow's `overlap` says: `queue` makes the new run wait behind it, `skip` records the start as skipped, `cancel` cancels the earlier run and starts the new one. A run started by hand or by readiness is never cancelled: the new run waits behind it. Two starts of one flow at the same moment, such as its schedule and a run by hand, decide one after the other, so the second always sees the first.

#### Scenario: The last run is still going, so the start is skipped

```gherkin
Given the flow "orders" runs on the schedule "* * * * *" and is switched on
And a run of the flow "orders" is waiting
When a minute passes
Then the list of runs shows a run of the flow "orders" started by its schedule, skipped, "previous run still going"
```

### Requirement: Missed starts are caught up as the flow says
The system SHALL treat a start it reaches more than a minute after its time as missed (the servers were down), and decide the missed starts as the flow's `catch-up` says: `latest` runs the newest and records the others as skipped, "caught up as one run"; `each` runs each, one after the other, up to 1,000; `none` records each as skipped, "missed while down".

#### Scenario: Three missed hourly starts are caught up as one run

```gherkin
Given the flow "orders" runs on the schedule "0 * * * *" and is switched on
And the flow "orders" last started on its schedule 3 hours ago
When the scheduler looks at the flow
Then one run of the flow "orders" started by its schedule is waiting
And 2 starts of the flow "orders" are skipped, "caught up as one run"
```

### Requirement: Exactly one server schedules
The system SHALL let one server at a time schedule, with every server able to take over within seconds when the one scheduling stops, and SHALL show which server schedules.

#### Scenario: Two servers make one run per start

```gherkin
Given the flow "orders" runs on the schedule "* * * * *" and is switched on
And two servers are running
When two minutes pass
Then each start of the flow "orders" has exactly one run
And the list of workers names one server as scheduling
```

#### Scenario: Another server takes over

```gherkin
Given two servers are running
And the list of workers names the first server as scheduling
When the first server stops
Then within half a minute the list of workers names the second server as scheduling
```

### Requirement: Each slice of the table runs on its own schedule
The system SHALL start a run of one slice at each time its row's schedule gives, apart from the other slices; a row with no schedule takes the flow's. Overlap, catch-up and pauses decide each slice's starts as they do a flow's.

#### Scenario: Three stores read at five, ten and fifteen past

```gherkin
Given the stores "store-01", "store-02" and "store-03" are scheduled at 5, 10 and 15 past each hour
And each store's source holds 2 sales
And a worker for the package is running
When the hour passes 5, 10 and 15 past
Then 3 runs of the flow "store-sales" succeed, one per store, each at its store's time
And the dataset "sales" has version 1 of each store's slice, with 2 records added
```

### Requirement: Each slice is read through its own row's source
The system SHALL read each slice through the source its row names, so stores on different source systems are read in one flow, and record each record under its row's slice.

#### Scenario: Stores on two source systems read in one run

```gherkin
Given the stores "store-01" and "store-03" read from source system A and "store-02" from source system B
And each store's source holds 2 sales
And a worker for the package is running
When the operator starts a run of the flow "store-sales"
Then the run succeeds
And each store's slice of the dataset "sales" holds the 2 sales of its own source
```

### Requirement: The Workers page shows who is running what
The system SHALL show anyone signed in, on the Workers page, each worker as the list of workers gives it: the code version it runs, the package versions it hosts, and when it was last heard from.

#### Scenario: A running worker shows with what it hosts

```gherkin
Given a worker for the package "orders" is running
And a viewer is signed in to the dashboard
When the viewer opens the Workers page
Then it shows one running worker hosting "orders" version "1.0", heard from within the last half minute
```

### Requirement: The Workers page points out a version no worker hosts
The system SHALL say, on the Workers page, which package versions waiting work needs and no worker hosts, in the words of the list of workers.

#### Scenario: Work for an unhosted version is pointed out on the page

```gherkin
Given a read of the dataset "orders" is waiting to run on "orders" version "1.0"
And the only worker running hosts "orders" version "2.0"
And a viewer is signed in to the dashboard
When the viewer opens the Workers page
Then the page says no worker hosts "orders" version "1.0", which waiting work needs
And the list of workers says the same
```

### Requirement: A read that never fits its time limit fails
The system SHALL fail a read that passes its time limit on every try, saying that each try starts over and how to give it more time.

#### Scenario: A read that stalls part of the way every time fails

```gherkin
Given a worker hosts the packages "orders" and "invoices"
And the read of the dataset "orders" stores its first record, then stalls, every time
When the worker has tried it six times
Then the read is failed, saying it is over its time limit and how to give it more time
And a read of the dataset "invoices" on the same worker ends done
```

### Requirement: Urgent work goes first
The system SHALL run a flow's waiting work in this order: what an operator asked for by hand, what a webhook or another event brought, the scheduled reads, and last the full comparison. Work already running is never stopped for it, and work further back still gets its turn.

#### Scenario: Order 1001's event passes a waiting comparison

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can list in full, delivered to the route "warehouse"
And a full comparison of the orders is waiting, and after it came the event of order 1001, status "paid"
When a worker that runs one piece of work at a time starts
Then order 1001 reaches the warehouse before the comparison reads any order
And the comparison still runs to its end
```

### Requirement: Only the source's own answer deletes a record
The system SHALL ask the source for each record a full read lacked, by its key, and delete only those the source says it doesn't have.

#### Scenario: An order cancelled at the source is deleted

```gherkin
Given a dataset of orders read in full, whose source can fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source no longer has order 1003
When a run of the orders ends
Then the source was asked for order 1003 by its key
And within 30 seconds the warehouse holds orders 1001 and 1002 only
```

#### Scenario: An order the list left out is kept

```gherkin
Given a dataset of orders read in full, whose source can fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source's list leaves out order 1003, which it still has
When a run of the orders ends
Then the run succeeds
And the warehouse still holds orders 1001, 1002 and 1003
```

### Requirement: An incomplete list fails the read
The system SHALL fail a full read, keeping nothing of it, when more than 50 of the first 100 answers about records it lacked say they are still at the source, and say what to do. A record the source gives no answer for is not counted.

#### Scenario: The source gives a third of its orders

```gherkin
Given a dataset of orders read in full, whose source can fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds 300 orders
And the source's list leaves out 200 of them, which it still has
When a run of the orders ends
Then the run fails, saying the source's list is incomplete and to look at the source before the next run
And the source was asked for 100 orders by their keys
And the warehouse still holds 300 orders
```

### Requirement: Checking deletes keeps to the call budget and goes on where it stopped
The system SHALL keep the checks of a full read within the source's call budget, and go on from the last record checked after a wait or a stop.

#### Scenario: 250 cancelled orders and a budget of 2 calls a minute

```gherkin
Given a dataset of orders read in full, whose source fetches all the orders it is asked for in one call, within a budget of 2 calls a minute
And the warehouse holds 1,000 orders, of which the source no longer has 250
When a run of the orders ends
Then each of the 250 orders was asked for once
And within 30 seconds the warehouse holds 750 orders
```

### Requirement: A record the source gives no answer for is kept
The system SHALL keep a record a full read lacked when the source still fails to answer for it after the last try, say in the log how many, and deliver the rest of the read.

#### Scenario: The source always fails on order 1002

```gherkin
Given a dataset of orders read in full, whose source can fetch 1 order a call, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source's list leaves out orders 1002 and 1003, fails when asked for order 1002, and no longer has order 1003
When a run of the orders ends
Then the run succeeds
And within 30 seconds the warehouse holds orders 1001 and 1002 only
And the read's log says 1 record was missing and could not be checked
```

### Requirement: A source that can't fetch one record deletes nothing
The system SHALL keep every record a full read lacked when its source can't fetch one by its key, and say in the log how many.

#### Scenario: The missing order is kept and counted

```gherkin
Given a dataset of orders read in full, whose source can't fetch an order by its key, delivered to the route "warehouse"
And the warehouse holds orders 1001, 1002 and 1003
And the source no longer has order 1003
When a run of the orders ends
Then the run succeeds
And the warehouse still holds orders 1001, 1002 and 1003
And the read's log says 1 record was missing and not deleted, as the source can't fetch by key
```

### Requirement: A killed read doesn't hold its slice for good
The system SHALL let a developer's next read of a slice go on once one that was killed has been silent for five minutes.

#### Scenario: The orders are read after a killed command

```gherkin
Given a dataset of orders that no flow reads
And a developer's read of a file into the orders was killed part way, more than five minutes ago
When the developer reads the file into the orders again
Then the read succeeds
And nothing of the killed read is kept
```
