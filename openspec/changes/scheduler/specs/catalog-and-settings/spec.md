# Catalog And Settings

## ADDED Requirements

### Requirement: A schedule is cron fields or an interval of a minute or more
The system SHALL take a flow's schedule as five cron fields, such as `5 * * * *`, or a fixed interval of a minute or more, such as `every 15m` or `every 2h`, and refuse anything else, saying what a schedule is. A shorter interval is refused, saying intervals under a minute come later.

#### Scenario: A schedule every 30 seconds is refused

```gherkin
Given "shop-flows 1.0" has been recorded
When the operator sets the schedule of "shop-flows.orders-flow" to "every 30s"
Then the change is refused, saying intervals under a minute come later
```
