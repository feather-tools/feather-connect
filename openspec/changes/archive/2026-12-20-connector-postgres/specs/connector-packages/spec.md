# Connector Packages

## ADDED Requirements

### Requirement: A flow names what a general stream or operation reads or writes
A *general* stream or operation is one a package offers for any table, report or list of the other system. The system SHALL let a flow name, when it uses a general stream or operation, what it reads or writes and its key, and for a stream how change is found, and record them in the catalog as the dataset's or route's.

#### Scenario: The daily report is keyed by its day

```gherkin
Given the till connector package offers the general stream "report"
When the developer declares the dataset "daily-takings" reading the stream "report" for the report "takings", keyed by "day", its changes found by "closed_at", and writes the catalog of "shop-flows 1.0"
Then the catalog shows the dataset "shop-flows.daily-takings" reading the report "takings" through the stream "report" of the till connector package
And it shows the dataset keyed by "day", its changes found by "closed_at"
```

#### Scenario: The prices route writes the price sheet by its code

```gherkin
Given the till connector package offers the general operation "sheet"
When the developer sends the dataset "daily-takings" to the operation "sheet" for the sheet "prices", keyed by "sku", and writes the catalog of "shop-flows 1.0"
Then the catalog shows the route "shop-flows.sheet" writing the sheet "prices" through the operation "sheet" of the till connector package, keyed by "sku"
```

### Requirement: A general stream used without its key is refused
The system SHALL refuse, when the code is loaded, a use of a general stream or operation that leaves out what it needs from the flow, saying what.

#### Scenario: A report without a key is refused

```gherkin
Given the till connector package offers the general stream "report"
When the developer declares the dataset "daily-takings" reading the stream "report" for the report "takings", its changes found by "closed_at", without a key
Then loading the flow is refused, saying the stream "report" needs a key from the flow
```

### Requirement: The self-check doesn't read a general stream
The system SHALL report a general stream as not tried when a package's connection is tested, since only a flow names what it reads.

#### Scenario: The report stream is not tried

```gherkin
Given both sides of "shop-till" have been set with keys the till accepts, and the till connector package offers the general stream "report"
When the operator tests the connection "shop-till"
Then the line for the stream "report" says it was not tried, because a flow names what it reads
```
