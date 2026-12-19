# Connections

## Purpose
A connection made by a connector package has two *sides*: the read side, which the package's
streams use, and the write side, which its operations use. Each side has its own settings and
secrets, such as its own address and its own user on the other system, so a read never holds the
credentials that can change data. The two sides are named read and write in every connector.
Testing such a connection runs the package's *self-check*, which changes nothing on the other
system. Covers R13.1 (the self-check) and R13.20.

## ADDED Requirements

### Requirement: A connection's read and write sides are set apart
The system SHALL keep a package's connection's settings and secrets for its read side and its write side apart, so setting one side never sets the other, and the list counts what is set on both sides together.

#### Scenario: Only the write side's key shows as set

```gherkin
Given "shop-flows 1.0" has been recorded, reading the stream "invoices" and writing the operation "prices" of the till connector package through the connection "shop-till"
When the operator sets the write side's secret "api-key" of "shop-till", giving the reason "the till's price user"
Then the connection "shop-till" shows the write side's "api-key" as set
And it shows the read side's "api-key" as not set
And the list of connections shows "shop-till" with 1 of 2 secrets set
```

### Requirement: A side that isn't set stops the call before it is made
The system SHALL fail a call that needs a side with no values before calling the other system, saying "read not configured" or "write not configured" and which connection to set.

#### Scenario: Prices wait for the write side

```gherkin
Given only the read side of "shop-till" has been set
When a run of the flow that sends prices through the operation "prices" delivers them
Then the delivery fails with "write not configured", naming the connection "shop-till"
And the till system was not called
```

### Requirement: The self-check says how each side, stream and operation went
The system SHALL report, when a package's connection is tested, a line for each side, each stream and each operation, and show those lines with the connection's last test.

#### Scenario: Every line is OK and no price changed

```gherkin
Given both sides of "shop-till" have been set with keys the till accepts
When the operator tests the connection "shop-till"
Then the test says OK, with a line each: the read side signed in, the write side signed in, the stream "invoices" read, the operation "prices" checked without writing
And the till system holds the same prices as before
```

#### Scenario: A connection with only its read side set tests its reads

```gherkin
Given only the read side of "shop-till" has been set, with a key the till accepts
When the operator tests the connection "shop-till"
Then the test says OK, with the read side signed in, the stream "invoices" read, and the write side not configured
```

#### Scenario: An operation that can't try a harmless write is only signed in

```gherkin
Given both sides of "shop-till" have been set, and the operation "stock" has no write that changes nothing
When the operator tests the connection "shop-till"
Then the line for the operation "stock" says it was not tried, because it can't be checked without writing
```

### Requirement: The self-check warns when both sides share credentials
The system SHALL warn, when a package's connection is tested, that writes are not separated from reads if both sides use the same credentials.

#### Scenario: Both sides set with one key

```gherkin
Given both sides of "shop-till" have been set with the same key
When the operator tests the connection "shop-till"
Then the test says OK with a warning that writes are not separated from reads
```

## MODIFIED Requirements

### Requirement: The work that uses a connection gets its values
The system SHALL give the work that runs through a connection the values in force of its settings and its secrets, and only that work, with every secret masked in what the work logs. For a connection made by a connector package, a stream's work gets only the read side's values and an operation's work only the write side's.

#### Scenario: A read uses the operator's base address and the API key, masked in its log

```gherkin
Given the operator has set the base address of "erp-prices" to "https://erp-test.example.test/api" and its secret "erp-api-key" to "k3y-0f-the-trial"
When a run of the flow that reads "shop-flows.prices" ends
Then the read used the base address "https://erp-test.example.test/api" and the key "k3y-0f-the-trial"
And the run's log shows the key only masked
```

#### Scenario: The invoices read never holds the write side's key

```gherkin
Given the operator has set the read side's "api-key" of "shop-till" to "r34d-k3y" and the write side's to "wr1te-k3y"
When a run of the flow that reads "shop-flows.invoices" ends
Then the read used the key "r34d-k3y"
And the read was never given "wr1te-k3y"
```
