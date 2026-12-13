# Flow Library

## ADDED Requirements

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
