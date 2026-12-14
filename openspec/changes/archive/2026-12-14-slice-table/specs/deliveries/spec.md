# Deliveries

## ADDED Requirements

### Requirement: One store's outage holds back only that store
The system SHALL deliver each version of a dataset fanned out over the table to every row's route, each on its own, so a row whose system is down fails and retries alone while the others are applied.

#### Scenario: Store 2's system is down

```gherkin
Given the flow "store-prices" sends the prices to every store's own route
And the system of "store-02" is down
And a worker for the package is running
When the operator starts a run of the flow "store-prices"
Then the deliveries of the price version to "store-pos-store-01" and "store-pos-store-03" are applied
And the delivery to "store-pos-store-02" is failed, to be tried again
When the system of "store-02" is back
Then the delivery to "store-pos-store-02" is applied
```
