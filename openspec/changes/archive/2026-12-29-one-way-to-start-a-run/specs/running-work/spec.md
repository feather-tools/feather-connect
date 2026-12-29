# Running Work

## MODIFIED Requirements

### Requirement: A start while the last run is going queues, is skipped or cancels it
The system SHALL decide a start of a flow whose last run is still waiting or running as the flow's `overlap` says: `queue` makes the new run wait behind it, `skip` records the start as skipped, `cancel` cancels the earlier run and starts the new one. A run started by hand or by readiness is never cancelled: the new run waits behind it. Two starts of one flow at the same moment, such as its schedule and a run by hand, decide one after the other, so the second always sees the first.

#### Scenario: The last run is still going, so the start is skipped

```gherkin
Given the flow "orders" runs on the schedule "* * * * *" and is switched on
And a run of the flow "orders" is waiting
When a minute passes
Then the list of runs shows a run of the flow "orders" started by its schedule, skipped, "previous run still going"
```
