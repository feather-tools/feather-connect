# Package Switch

## ADDED Requirements

### Requirement: A switch never takes fetch away from pushed data
The system SHALL refuse a switch, a switch back included, to a version whose source for a pushed dataset can't fetch one record by its key when the dataset's last recorded definition could, and say what to do: keep the fetch or put that data in a new dataset; going back, switch the flow off and publish a fix that keeps the fetch.

#### Scenario: A version whose orders can't be fetched is refused

```gherkin
Given "shop-flows 1.3" is switched on on "staging", whose orders the shop pushes as events and can fetch one by one
And the operator has installed "shop-flows 1.4", whose orders the shop can't fetch one by one, on "staging"
When the operator switches "shop-flows" to "1.4" on "staging"
Then the switch is refused, saying the orders' source must keep its fetch by key, or the data go to a new dataset
And "shop-flows 1.3" is still switched on on "staging"
```

#### Scenario: Going back to a version whose orders can't be fetched is refused

```gherkin
Given "shop-flows 1.3" was switched on on "staging", whose orders the shop pushes as events but can't fetch one by one
And "shop-flows 1.4" is switched on on "staging" since, whose orders the shop can fetch one by one
When the operator switches "shop-flows" back to "1.3" on "staging"
Then the switch is refused, saying to switch the flow off and publish a fix that keeps the orders' fetch by key
And "shop-flows 1.4" is still switched on on "staging"
```
