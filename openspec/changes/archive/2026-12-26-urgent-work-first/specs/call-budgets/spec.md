# call-budgets

## ADDED Requirements

### Requirement: Urgent work keeps a share of the source's calls
The system SHALL keep a tenth of a budget's calls out of reach of scheduled reads, and a tenth out of reach of events and syncs by hand, when a dataset reading through that budget can read a single record by its key, so neither can use up the other's calls.

#### Scenario: Order 1001's event is read while a long read waits

```gherkin
Given "shop-api" allows 20 calls a day
And the dataset "arrivals" is told of changes by events that only name the order, and reads each through "shop-api"
And the read of "orders" needs 30 calls through "shop-api", and is waiting for it after 18 calls
When an event names order 1001 of "arrivals"
Then the dataset "arrivals" comes to hold order 1001
And the shop has answered 19 calls today
```
