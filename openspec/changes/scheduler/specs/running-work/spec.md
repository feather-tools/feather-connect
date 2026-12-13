# Running Work

## ADDED Requirements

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
The system SHALL decide a start of a flow whose last run is still waiting or running as the flow's `overlap` says: `queue` makes the new run wait behind it, `skip` records the start as skipped, `cancel` cancels the earlier run and starts the new one. A run started by hand or by readiness is never cancelled: the new run waits behind it.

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
