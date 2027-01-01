# flow-library

## ADDED Requirements

### Requirement: A connector's setting takes the environment's value, else the code's
The system SHALL give each setting a connector declares the value set for the environment, else the code's default, say which of them set it, and refuse a value of the wrong type, saying what is expected.

#### Scenario: The environment's batch size is in force

```gherkin
Given the developer has written the flow "orders-sync", whose destination "crm" has a batch size, a whole number of 500 by default, and a region, "eu" or "in", "in" by default
When the settings of "crm" are read with its batch size set to 100 for the environment
Then the batch size in force is 100, set by the environment
And the region in force is "in", set by the code
```

#### Scenario: A batch size that is not a number is refused

```gherkin
Given the developer has written the flow "orders-sync", whose destination "crm" has a batch size, a whole number of 500 by default
When the settings of "crm" are read with its batch size set to "many" for the environment
Then they are refused, saying the batch size set for the environment is not a whole number
And they say to give a whole number, such as 500
```

### Requirement: A field that changes on every read makes no change
The system SHALL leave the fields a dataset names, such as the time a record was read, out of what makes a record changed, so reading it again with only those fields different sends nothing.

#### Scenario: A new read time alone is no change

```gherkin
Given a hub of the developer's own is running, with a worker
And the developer has tried the flow "orders-sync" of the project "shop-flows" on their hub, each record saying when it was read, which the dataset leaves out of what makes a change
When the developer changes only when each record was read and tries the flow "orders-sync" again
Then the answer says the run read 3 records, 0 new and 3 unchanged, and its destination received 0
```

### Requirement: A slice is named by the label the code gives
The system SHALL name each slice by the label the flow's code gives it, from the slice's values, wherever the hub shows the slice.

#### Scenario: Two stores shown by their names

```gherkin
Given the stores "store-01" and "store-02", which the package's code labels "North" and "South"
And each store's source holds 2 sales
And a worker for the package is running
When the operator starts a run of the flow "store-sales"
Then the run succeeds
And the dataset "sales" shows its slices as "North" and "South"
```

## REMOVED Requirements

### Requirement: A connector's setting takes the environment's value, else the project's, else the code's
**Reason**: The project's values (`[settings.<name>]` in `fcon.toml`) were read only by the local run, removed with #271; no hub reads them (the owner, 1-Jan-2027: "remove the settings").
**Migration**: Set the value on the hub, as an operator's value of the dataset or route, or give the setting a default in the code.
