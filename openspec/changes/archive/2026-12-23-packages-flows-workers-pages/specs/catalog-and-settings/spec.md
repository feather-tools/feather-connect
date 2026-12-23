# Catalog and Settings

## ADDED Requirements

### Requirement: The Flows pages are an operator's
The system SHALL show the Flows pages only to an operator or anyone above, and refuse a viewer who opens or posts to one.

#### Scenario: A viewer is refused the Flows page

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And a viewer is signed in to the dashboard
When the viewer opens the Flows page
Then the viewer is refused the page
And a change of "shop-flows.daily" the viewer sends is refused
```

### Requirement: The Flows page shows each flow's switch, schedule and last run
The system SHALL list, on the Flows page, each flow with its package, whether it is on, its schedule in force and where that came from, and its last run, as the command line gives them.

#### Scenario: A flow that has never run, on its code's schedule

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And an operator is signed in to the dashboard
When the operator opens the Flows page
Then it lists "shop-flows.daily" of "shop-flows 1.0", off, with the schedule "every 15m" from the code, never run
```

#### Scenario: A flow that ran, on the operator's schedule

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And the operator has set the schedule of "shop-flows.daily" to "every 1h" and switched it on
And a run of "shop-flows.daily" has succeeded
And an operator is signed in to the dashboard
When the operator opens the Flows page
Then it lists "shop-flows.daily" of "shop-flows 1.0", on, with the schedule "every 1h" from the operator, its last run succeeded
```

### Requirement: An operator switches a flow on or off on the pages
The system SHALL let an operator switch a flow on or off with one press, on the Flows page or on the flow's page, after giving a reason where the environment needs one.

#### Scenario: Switched on in the list, off on its page

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And an operator is signed in to the dashboard
When the operator switches "shop-flows.daily" on, on the Flows page
Then the Flows page shows "shop-flows.daily" on
And the settings of "shop-flows.daily" show it "on", set by the operator
When the operator switches "shop-flows.daily" off, on its page
Then the page of the flow shows it off
```

#### Scenario: A double click switches a flow on once

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks the switch of "shop-flows.daily" on the Flows page
Then "shop-flows.daily" is on, changed once
```

### Requirement: An operator changes a flow's schedule on its page
The system SHALL let an operator change a flow's schedule and the time zone it is read in on the flow's page, and go back to the code's, showing the value in force and its source each time.

#### Scenario: A new schedule, then the code's again

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And an operator is signed in to the dashboard
When the operator changes the schedule of "shop-flows.daily" on its page to "0 6 * * *"
Then the page of the flow shows the schedule "0 6 * * *" from the operator, with who and when
When the operator goes back to the code's schedule of "shop-flows.daily" on its page
Then the page of the flow shows the schedule "every 15m" from the code
```

#### Scenario: The schedule is read in another time zone

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And an operator is signed in to the dashboard
When the operator changes the time zone of "shop-flows.daily" on its page to "Europe/Paris"
Then the page of the flow shows the time zone "Europe/Paris" from the operator, with who and when
```

### Requirement: A flow's change made since the page was read is refused
The system SHALL refuse a change of a flow sent from a page read before someone else changed the same setting, say so, and show the value in force.

#### Scenario: The second of two operators' schedules is refused

```gherkin
Given "shop-flows 1.0" has been recorded, its flow "shop-flows.daily" with the schedule "every 15m"
And an operator is signed in to the dashboard
And the operator has the schedule of "shop-flows.daily" open on its page
And another operator has set the schedule of "shop-flows.daily" to "every 1h"
When the operator saves the schedule "every 5m"
Then the page of the flow says someone else changed the schedule since it was read
And the page of the flow shows the schedule "every 1h" from the operator, with who and when
```
