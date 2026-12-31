# dev-loop

## ADDED Requirements

### Requirement: The hub's address and token come from the project's own file
The system SHALL take the address and the token of the developer's hub from the ".env" file of the project's folder when the environment gives none.

#### Scenario: A hub named in the project's file

```gherkin
Given a hub of the developer's own is running, with a worker
And the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the project's ".env" file gives the hub's address and token
When the developer tries the flow "orders-sync", with nothing about the hub in the environment
Then the answer says the run read 3 records, all 3 new, and its destination received all 3
```
