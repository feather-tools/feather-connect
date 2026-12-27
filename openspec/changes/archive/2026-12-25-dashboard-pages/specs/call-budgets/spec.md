# Call Budgets

## ADDED Requirements

### Requirement: A budget's use on a page
The system SHALL show anyone signed in each budget with its connection, its limits, the calls used and the work waiting for it.

#### Scenario: The shop's budget is used up

```gherkin
Given the read of "orders" is waiting for "shop-api", which allows 100 calls a day, all used
And a viewer is signed in to the dashboard
When the viewer opens the budgets page
Then it shows "shop-api" with 100 of 100 calls a day used, and 1 task waiting for it
```
