# Run monitoring

## ADDED Requirements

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
