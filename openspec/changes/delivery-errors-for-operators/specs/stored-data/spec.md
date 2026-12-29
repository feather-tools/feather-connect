# stored-data

## ADDED Requirements

### Requirement: A record's page tells an operator why it failed on a route
The system SHALL show an operator, beside how a record stands on a route, why its delivery failed, is being tried again, or why the destination refused it. A viewer sees how it stands, without why.

#### Scenario: Order 1002's failed delivery explained to an operator

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator follows order 1002 on the Data pages
Then it shows order 1002 failed at the warehouse, saying "the warehouse failed the slice"
```

#### Scenario: A viewer sees only that order 1002 failed

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And a viewer is signed in to the dashboard
When the viewer follows order 1002 on the Data pages
Then it shows order 1002 failed at the warehouse, without saying why
```
