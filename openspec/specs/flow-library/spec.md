# Flow Library

## Purpose
A developer writes a flow in Python with the flow library: a few declarations say where a
dataset's records come from, which field identifies a record (its key), how the dataset is split
into slices (such as one day's orders), how change is found, the shape its records must have,
and which destinations its flow sends it to. Behaviour beyond the defaults is a function the
developer writes, not a switch. The product reads the declarations without running the flow,
connecting anywhere or reading a secret, and records them in its catalog. A connector, the code
that talks to a source or a destination, declares its settings, such as a batch size, with their
types and defaults; its value is the code's, unless an operator sets one for the environment the
flow runs in (a deployment such as production). Covers R1.1, R1.2, R1.9 (the layers in the
code), R1.10 and R4.5.

## Requirements

### Requirement: The catalog is written from the Python code
The system SHALL write a package version's catalog from its Python code, without running a flow, connecting anywhere or reading a secret, in the form the product records as it is.

#### Scenario: The catalog lists the flow, its dataset and its routes

```gherkin
Given the developer has written the flow "orders-sync": the dataset "orders" keyed by "order_id", split by the day of "created_at", its changes found by "updated_at", sent to the destinations "dw" and "crm"
When the developer writes the catalog of "shop-flows 1.0" from that code and records it
Then the catalog lists the flow "shop-flows.orders-sync", the dataset "shop-flows.orders" and the routes "shop-flows.dw" and "shop-flows.crm", each from "shop-flows 1.0"
```

### Requirement: The catalog describes each connector's settings
The system SHALL describe in the catalog each setting a connector declares, with its type and default, and each secret by its name alone, so the product can check an operator's values without running the code.

#### Scenario: The catalog describes the batch size and names the secret

```gherkin
Given the developer has written the flow "orders-sync", whose destination "crm" has a batch size, a whole number of 500 by default, and the secret "crm_token", which has no value anywhere
When the developer writes the catalog of "shop-flows 1.0" from that code
Then the catalog describes the batch size of the route "shop-flows.crm" as a whole number, 500 by default
And it names the secret "crm_token", without a value
```

### Requirement: A secret's value is never shown
The system SHALL show a secret by its name only, even once its value is known.

#### Scenario: The settings show the secret masked

```gherkin
Given the developer has written the flow "orders-sync", whose destination "crm" has the secret "crm_token"
When the settings of "crm" are read with the value of "crm_token" set for the environment
Then the settings show the secret "crm_token" masked, without its value
```

### Requirement: A mistake in the code says what is wrong and how to fix it
The system SHALL refuse a declaration that is wrong, saying what is wrong, where, and how to fix it.

#### Scenario: A dataset without a key is refused

```gherkin
Given the developer has written the flow "orders-sync", its dataset "orders" declared without a key
When the developer writes the catalog of "shop-flows 1.0" from that code
Then it is refused, saying the dataset "orders" has no key
And it says to name the field that identifies a record
```

### Requirement: Records are checked against the declared shape
The system SHALL check each record a read gives against the dataset's declared shape and set an invalid one aside with its reason while the rest go on, or, when the flow asks for it, fail the whole read.

#### Scenario: An order without a total is set aside

```gherkin
Given the developer has written the flow "orders-sync", its dataset "orders" declaring the shape: "order_id" a whole number, "total" a decimal
When orders 1001 and 1002 are checked against that shape, order 1002 without its total
Then order 1001 goes on
And order 1002 is set aside, because its total is missing
```

#### Scenario: The flow asks for the whole read to fail

```gherkin
Given the developer has written the flow "orders-sync", its dataset "orders" declaring the shape: "order_id" a whole number, "total" a decimal, and that an invalid record fails the read
When orders 1001 and 1002 are checked against that shape, order 1002 without its total
Then the whole read fails, because the total of order 1002 is missing
```

### Requirement: A package says which contract it was written for
The system SHALL refuse a package written for a contract of the flow library that this library does not support, saying which contracts it supports and what to do.

#### Scenario: A package written for a newer contract is refused

```gherkin
Given the developer has written the flow "orders-sync" for contract 2 of the flow library
When the flow library checks the contract of "shop-flows 1.0"
Then it is refused, saying the package targets contract 2 and this flow library supports contract 1
And it says to install a flow library that supports contract 2
```

#### Scenario: A package written for this contract is accepted

```gherkin
Given the developer has written the flow "orders-sync" for contract 1 of the flow library
When the flow library checks the contract of "shop-flows 1.0"
Then it is accepted
```

### Requirement: A table in the package lists a dataset's slices
The system SHALL let a developer list, in the flow package's code, the sites a flow serves (such as stores), each row naming its slice, the source it is read through, the destination it receives through and its schedule. A dataset read from the table has one slice per row, known before anything is read, and each record belongs to the row it was read through.

#### Scenario: The catalog lists a slice per store

```gherkin
Given a package whose table lists the stores "store-01", "store-02" and "store-03"
And the dataset "sales" is read from the table
When the developer records the package
Then the dataset "sales" lists the slices "store-01", "store-02" and "store-03"
```

### Requirement: A route can fan out over the table
The system SHALL turn a route given the table into one route per row, named after the route and the row, each sending to that row's destination.

#### Scenario: Prices go to each store's own route

```gherkin
Given a package whose table lists the stores "store-01", "store-02" and "store-03"
And the flow "store-prices" sends its dataset to the table under the route name "store-pos"
When the developer records the package
Then the flow "store-prices" has the routes "store-pos-store-01", "store-pos-store-02" and "store-pos-store-03"
```

### Requirement: A table that can't be used is refused
The system SHALL refuse a table with two rows of one name, a dataset read from a table whose row has no source, and a route fanned out over a table whose row has no destination, saying which row and how to fix it.

#### Scenario: A store without a source is refused

```gherkin
Given a package whose table lists the store "store-02" with no source
And the dataset "sales" is read from the table
When the developer records the package
Then it is refused, saying the store "store-02" has no source to read through
```

### Requirement: A connector can do without a secret it declares optional
The system SHALL let a connector declare a secret that may be left unset, and give the connector none when it has no value, instead of refusing its settings.

#### Scenario: The settings are read without the optional secret

```gherkin
Given the developer has written the flow "orders-sync", whose destination "crm" can do without the secret "crm_token"
When the settings of "crm" are read with no value of "crm_token" anywhere
Then the settings are in force, with no secret "crm_token"
```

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

### Requirement: A destination says how it writes
The system SHALL take how a route writes, updating by key, replacing a whole slice or appending, from its destination alone, and refuse a destination that doesn't say, telling the developer what to add.

#### Scenario: A destination that doesn't say how it writes is refused

```gherkin
Given the developer has written the flow "orders-sync", whose own destination "crm" doesn't say how it writes
When the developer writes the catalog of "shop-flows 1.0" from that code
Then it is refused, saying the destination "crm" doesn't say how it writes
And it says to give the destination a write mode of "upsert", "replace_slice" or "append"
```

### Requirement: A route that replaces whole slices doesn't wait for a parent
The system SHALL refuse, when the code is checked, a route that both replaces whole slices and waits for a parent route, saying to update by key or leave out the parent, since a child left out of a slice's replacement would be removed from the destination.

#### Scenario: A replacing route with a parent is refused

```gherkin
Given the developer has written the flow "orders-sync", whose own destination "crm" replaces whole slices and waits for a parent
When the developer writes the catalog of "shop-flows 1.0" from that code
Then it is refused, saying the route "crm" replaces whole slices and waits for a parent
And it says to update by key or to leave out the parent
```
