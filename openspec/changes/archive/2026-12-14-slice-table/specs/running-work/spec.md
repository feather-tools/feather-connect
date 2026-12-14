# Running Work

## ADDED Requirements

### Requirement: Each slice of the table runs on its own schedule
The system SHALL start a run of one slice at each time its row's schedule gives, apart from the other slices; a row with no schedule takes the flow's. Overlap, catch-up and pauses decide each slice's starts as they do a flow's.

#### Scenario: Three stores read at five, ten and fifteen past

```gherkin
Given the stores "store-01", "store-02" and "store-03" are scheduled at 5, 10 and 15 past each hour
And each store's source holds 2 sales
And a worker for the package is running
When the hour passes 5, 10 and 15 past
Then 3 runs of the flow "store-sales" succeed, one per store, each at its store's time
And the dataset "sales" has version 1 of each store's slice, with 2 records added
```

### Requirement: Each slice is read through its own row's source
The system SHALL read each slice through the source its row names, so stores on different source systems are read in one flow, and record each record under its row's slice.

#### Scenario: Stores on two source systems read in one run

```gherkin
Given the stores "store-01" and "store-03" read from source system A and "store-02" from source system B
And each store's source holds 2 sales
And a worker for the package is running
When the operator starts a run of the flow "store-sales"
Then the run succeeds
And each store's slice of the dataset "sales" holds the 2 sales of its own source
```
