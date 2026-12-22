# connector-packages Specification

## Purpose
A *connector package* is the code that talks to one outside system or protocol, shipped and
versioned on its own, apart from any flow. It offers *streams*, named reads such as "invoices",
and *operations*, named writes such as "prices", each with the field that identifies a record (its
key), its fields, how change is found and its default settings. It says what it can do: how it
reads, how a write is safe to repeat, what it does with a delete and its call limits. A
developer uses a stream or an operation by its name, sets only the settings the package lets a
flow set, and can add a stream or operation of their own, or build on one, without changing the
package. A package someone else wrote installs and works like a built-in one. A built-in package
is shown as "Connector for" the system it connects to. The examples use a package for a shop's
till system. Covers R13.1 (the listing), R13.6, R13.13 and R13.14; R13.15 to R13.17 are kept by
review.

## Requirements

### Requirement: A flow uses a stream or an operation by its name
The system SHALL let a flow read through a package's stream and write through a package's operation by name.

#### Scenario: The invoices dataset reads the stream "invoices"

```gherkin
Given the till connector package offers the stream "invoices", keyed by "invoice_id", its changes found by "updated_at"
When the developer declares the dataset "invoices" reading the stream "invoices" through the connection "shop-till", and writes the catalog of "shop-flows 1.0"
Then the catalog shows the dataset "shop-flows.invoices" reading the stream "invoices" of the till connector package
And it shows the dataset keyed by "invoice_id", its changes found by "updated_at"
```

#### Scenario: The prices route writes through the operation "prices"

```gherkin
Given the till connector package offers the operation "prices", keyed by "sku"
When the developer sends the dataset "invoices" to the operation "prices" through the connection "shop-till", and writes the catalog of "shop-flows 1.0"
Then the catalog shows the route "shop-flows.prices" writing through the operation "prices" of the till connector package
```

### Requirement: A dataset's own key and change win over the stream's
The system SHALL use the key and the way change is found that a dataset gives itself, in place of its stream's.

#### Scenario: The invoices dataset is keyed by its number

```gherkin
Given the till connector package's stream "invoices" is keyed by "invoice_id"
When the developer declares the dataset "invoices" reading the stream "invoices", keyed by "invoice_number", and writes the catalog of "shop-flows 1.0"
Then the catalog shows the dataset "shop-flows.invoices" keyed by "invoice_number"
```

### Requirement: A flow sets only what the package lets it set
The system SHALL refuse, when the code is loaded, a setting the package does not let a flow set for that stream or operation, saying which ones it does.

#### Scenario: The price list can be set, the batch size cannot

```gherkin
Given the till connector package lets a flow set the price list of the operation "prices", and not its batch size
When the developer writes through the operation "prices" with the price list "Retail" and a batch size of 50
Then loading the flow is refused, saying the operation "prices" does not let a flow set the batch size
And it says a flow can set the price list
```

### Requirement: A flow adds to a package without changing it
The system SHALL let a flow add a stream or operation of its own on a package's connection, or build on one of the package's under its name, and use it like the package's own, with the package unchanged.

#### Scenario: The flow's own refunds stream shows in the catalog

```gherkin
Given the till connector package offers no stream "refunds"
When the developer adds the stream "refunds" in the flow's own code, keyed by "refund_id", on the till package's connection "shop-till", and writes the catalog of "shop-flows 1.0"
Then the catalog shows the dataset "shop-flows.refunds" reading the flow's own stream "refunds" through "shop-till"
And the till connector package installed is unchanged
```

#### Scenario: The flow's own invoices stream skips test invoices

```gherkin
Given the till connector package's stream "invoices" gives invoices 1001 and 1002, invoice 1002 marked as a test
When the developer builds on the stream "invoices" in the flow's own code to skip test invoices, and the flow reads it
Then the dataset "shop-flows.invoices" holds invoice 1001 only
And the catalog shows the dataset reading the flow's own "invoices", built on the till connector package's
```

### Requirement: A package someone else wrote works like a built-in one
The system SHALL let a flow use a connector package someone else wrote, installed like any library, exactly as it uses a built-in one, with no change to the product.

#### Scenario: The customer's loyalty package is used beside the till package

```gherkin
Given the customer's own loyalty connector package, which the product does not ship, offers the stream "members"
When the developer declares the dataset "members" reading the stream "members" through the connection "shop-loyalty", and writes the catalog of "shop-flows 1.0"
Then the catalog shows the dataset "shop-flows.members" reading the stream "members" of the loyalty connector package
```

### Requirement: The catalog records the package version each dataset and route uses
The system SHALL record, with each dataset and route, the version of its connector package installed when the catalog was written, so a later version of the package shows as a change.

#### Scenario: A newer package version shows in the next recorded version

```gherkin
Given "shop-flows 1.0" was recorded with the till connector package 1.2
When the developer installs the till connector package 1.3 and records "shop-flows 1.1"
Then "shop-flows 1.1" shows the dataset "shop-flows.invoices" reading the stream "invoices" of the till connector package 1.3
And "shop-flows 1.0" still shows version 1.2
```

### Requirement: Connector packages in use are listed with what they can do
The system SHALL list, from the command line and on a page of the dashboard, the connector packages the recorded flows use: each one's name and version, its streams and operations, what it can do, and which flows use it.

#### Scenario: The till package is listed with its stream, operation and limits

```gherkin
Given "shop-flows 1.0" has been recorded, reading the stream "invoices" and writing the operation "prices" of the till connector package 1.2, which allows 100 calls a minute
When the operator lists the connector packages
Then the list shows "Connector for Till" 1.2, used by "shop-flows"
And it shows the stream "invoices", read by changes since a time, and the operation "prices", safe to repeat because it updates by key
And it shows a limit of 100 calls a minute
```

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
