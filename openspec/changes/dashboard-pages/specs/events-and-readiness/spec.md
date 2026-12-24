# Events and Readiness

## ADDED Requirements

### Requirement: Why a flow waits, on a page
The system SHALL show anyone signed in each period a flow waits for, and what it still waits for.

#### Scenario: The day's report waits for the order lines, on the page

```gherkin
Given the flow "daily-report" waits for orders and order lines, each read through the day
And the user has read the orders of 18 Oct 2026, after the day has ended
And a viewer is signed in to the dashboard
When the viewer opens the readiness page
Then it shows the day 18 Oct 2026 of "daily-report" waiting for order lines
```
