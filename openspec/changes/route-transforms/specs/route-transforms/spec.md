# Route Transforms

## Purpose
A route is one destination a dataset is sent to. Each route can shape what it sends with a
transform, a plain function the developer writes: it changes a record, leaves it out, or splits it
into several pieces, such as one line per item of an order; or it changes a whole block (a batch of
records sent together) at once, as a table. The stored record stays as it was; only what that route
sends changes, and the ledger keeps what was sent. A record is deleted at the destination only when it
is deleted at the source or the route's transform returns `Delete()` for it: a record or piece
the transform no longer sends stays there as it was. A transform can look up another
dataset, such as the customers behind the orders; one delivery uses one state of that dataset
throughout, retries and replays included, and records which. Covers R4.1 and R4.3.

## ADDED Requirements

### Requirement: A route changes what it sends
The system SHALL send each route's records through that route's transform, so each destination gets its own shape while the other routes get the stored record.

#### Scenario: The CRM gets the order's total in cents

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with a total of 12.50 from memory, sent to the destinations "dw" and "crm"
And the route "crm" turns each order's total into cents
When the test runs the flow
Then "crm" received order 1001 with a total of 1250
And "dw" received order 1001 with a total of 12.50
```

### Requirement: A route leaves out records
The system SHALL send nothing to a route for a record its transform leaves out, while the other routes still get it.

#### Scenario: The CRM does not get a test order

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with a total of 12.50 and the test order 1002 from memory, sent to the destinations "dw" and "crm"
And the route "crm" leaves out test orders
When the test runs the flow
Then "crm" received order 1001 only
And "dw" received orders 1001 and 1002
```

### Requirement: A route splits a record into pieces
The system SHALL send each piece of a split record as a record of its own, with its own answer and its own id at the destination.

#### Scenario: The ledger gets one line per item

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, sent to the destination "ledger"
And the route "ledger" splits each order into one line per item
When the test runs the flow
Then "ledger" received the lines "1001 pen" and "1001 ink", each with its own id
```

### Requirement: A piece a record no longer makes is kept
The system SHALL send no delete for a piece that a changed record no longer splits into: the destination keeps it as it was, and the pieces the record still makes are sent again. Only a deletion at the source or the transform's `Delete()` deletes a piece.

#### Scenario: A removed item's line stays at the ledger

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, sent to the destination "ledger"
And the route "ledger" splits each order into one line per item
And the test has run the flow once
When the item "ink" is removed from order 1001 and the test runs the flow again
Then "ledger" received no delete
And the line "1001 ink" is still at "ledger"
```

### Requirement: A record a route now leaves out stays at the destination
The system SHALL send no delete for a record that a route's transform leaves out after it was sent: the destination keeps it as it was.

#### Scenario: An order that became a test order stays at the CRM

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with a total of 12.50 from memory, sent to the destinations "dw" and "crm"
And the route "crm" leaves out test orders
And the test has run the flow once
When order 1001 is marked as a test order and the test runs the flow again
Then "crm" received nothing
And order 1001 is still at "crm"
```

### Requirement: A route deletes a record when its transform says so
The system SHALL delete at the destination every piece a record was sent as when the route's transform returns `Delete()` for it, and fail the delivery when a transform deletes one piece of a record while it keeps another.

#### Scenario: A cancelled order's lines are deleted

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, sent to the destination "ledger"
And the route "ledger" splits each order into one line per item, and deletes cancelled orders
And the test has run the flow once
When order 1001 is cancelled and the test runs the flow again
Then "ledger" received a delete of the lines "1001 pen" and "1001 ink"
```

### Requirement: A deleted record reaches each route through its transform
The system SHALL show a route's transform a deleted record as it was last stored, so it can turn the delete into the destination's own key.

#### Scenario: The CRM deletes by its own customer key

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 of customer 7 from memory, read whole each time and deleting up to all of them without approval, sent to the destination "crm"
And the route "crm" sends each order under the key "7-1001", made from its customer and number
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then "crm" received a delete of "7-1001"
```

### Requirement: Deleting a split record deletes every piece
The system SHALL delete every piece a deleted record was split into, each with its own id at the destination.

#### Scenario: Deleting an order deletes all its lines

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, read whole each time and deleting up to all of them without approval, sent to the destination "ledger"
And the route "ledger" splits each order into one line per item
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then "ledger" received a delete of the lines "1001 pen" and "1001 ink"
```

### Requirement: A route can leave out deletes
The system SHALL send no delete to a route whose transform leaves the delete out, not even of a split record's pieces.

#### Scenario: A ledger that keeps history gets no delete

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, read whole each time and deleting up to all of them without approval, sent to the destination "ledger"
And the route "ledger" splits each order into one line per item, and leaves out every delete
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then "ledger" received nothing
```

### Requirement: A delete cannot be split
The system SHALL fail the delivery, saying a delete cannot be split, when a route's transform turns a delete into several pieces.

#### Scenario: Splitting a delete fails the delivery

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 with the items "pen" and "ink" from memory, read whole each time and deleting up to all of them without approval, sent to the destination "ledger"
And the route "ledger" splits every order into one line per item, deletes included
And the test has run the flow once
When order 1001 is gone from the source and the test runs the flow again
Then the delivery to "ledger" failed, because "a delete cannot be split"
```

### Requirement: A route changes a block at a time
The system SHALL let a route's transform take a whole block of records as a table and return the table to send, for work that is faster on many records at once.

#### Scenario: The warehouse gets every total rounded at once

```gherkin
Given the developer's test gives the flow "orders-sync" the orders 1001 with a total of 12.50 and 1002 with a total of 7.20 from memory, sent to the destination "dw"
And the route "dw" rounds every total in a block to whole numbers, as a table
When the test runs the flow
Then "dw" received order 1001 with a total of 13 and order 1002 with a total of 7
```

### Requirement: A transform looks up another dataset
The system SHALL let a transform look up records of another dataset by key, such as the customer behind an order, as that dataset was when the run started.

#### Scenario: The CRM gets the customer's name

```gherkin
Given the developer's test gives the flow "orders-sync" the order 1001 of customer 7 from memory, sent to the destination "crm"
And the dataset "customers" holds customer 7 named "Ada"
And the route "crm" adds the customer's name to each order
When the test runs the flow
Then "crm" received order 1001 with the customer name "Ada"
```

### Requirement: One delivery sees one state of what it looks up
The system SHALL fix the state of each dataset a delivery looks up at its first attempt and show it with the delivery, so every retry and every replay of that delivery sees the same records even if the dataset changed in between.

#### Scenario: A retry still sends the name the first attempt saw

```gherkin
Given a dataset of orders on "staging", delivered to the route "crm", which adds the customer's name to each order
And the dataset "customers" holds customer 7 named "Ada", as its version 1
And the user has read order 1001 of customer 7
And the first attempt to deliver version 1 to "crm" asks to try again
When customer 7 is renamed "Ada Lovelace" and the delivery is tried again
Then "crm" received order 1001 with the customer name "Ada"
And the delivery says it looked up "customers" as of its version 1
```

#### Scenario: A replay sends the name the first delivery saw

```gherkin
Given a dataset of orders on "staging", delivered to the route "crm", which adds the customer's name to each order
And the dataset "customers" holds customer 7 named "Ada", as its version 1
And the user has read order 1001 of customer 7, and it has reached "crm"
When customer 7 is renamed "Ada Lovelace" and the user replays version 1 to "crm"
Then "crm" received order 1001 with the customer name "Ada" again
```

### Requirement: One read sees one state of what it looks up
The system SHALL fix the state of each dataset a read's transform looks up at the read's first attempt, and show it with the version it makes.

#### Scenario: A version says which customers it was cleaned with

```gherkin
Given a dataset of orders on "staging" whose transform adds the customer's name to each order
And the dataset "customers" holds customer 7 named "Ada", as its version 1
When the user reads order 1001 of customer 7
Then version 1 of the orders holds order 1001 with the customer name "Ada"
And the version says it looked up "customers" as of its version 1
```
