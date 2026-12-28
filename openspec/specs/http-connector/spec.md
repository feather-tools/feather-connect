# http-connector Specification

## Purpose
Many systems answer *JSON* over a web API: a program asks an address for records and gets them as
text it can read, usually a page at a time. The built-in connector for JSON web APIs reads and
writes such a system without a connector written for it. A developer describes the API in the
flow: the path, where the records are in the answer, the field that identifies one (its *key*),
how pages follow each other, how to ask for what changed, how to fetch one record, and how to
write one so that a repeat does no harm. Where no named way fits how pages follow or where the
records are, the flow gives a small function of its own for that part. A record missing from a
list is kept: the hub deletes one only when the API marks it as deleted or, asked for it by its
id, says it is not there. The address and the sign-in are the operator's (the
sign-in-choice capability). The examples use a shop's API with its orders, keyed by "id", and
its prices, keyed by "sku". Covers R13.3 (web APIs that answer JSON) and R13.14 for this package.

## Requirements

### Requirement: The flow says where the records are
The system SHALL read the records a flow describes by their path and its parameters, their place in the answer, or a function of the flow's own that finds them, and their key, and fail a read whose answer holds no list there, saying where it looked.

#### Scenario: The orders are read from inside the answer

```gherkin
Given the shop's API answers "/orders" with the orders 1001 and 1002 as the list "orders" inside "data"
When the developer declares the dataset "orders" reading "/orders" through "shop-api", its records at "data.orders", keyed by "id", and the flow reads it
Then the dataset "orders" holds the orders 1001 and 1002
```

#### Scenario: Only the paid orders are asked for

```gherkin
Given the shop's API has order 1001 paid and order 1002 waiting for payment, and answers "/orders" with the orders of the "status" it is asked for
When the developer declares the dataset "orders" reading "/orders" with the "status" "paid", and the flow reads it
Then the dataset "orders" holds order 1001 only
```

#### Scenario: Orders kept under their numbers are found by the flow's own function

```gherkin
Given the shop's API answers "/orders" with the orders 1001 and 1002 each under its number, not in a list
When the flow, which gives a function that finds them, reads the dataset "orders"
Then the dataset "orders" holds the orders 1001 and 1002
```

#### Scenario: A wrong place fails the read

```gherkin
Given the dataset "orders" holds the orders 1001 and 1002, and now looks for its records at "data.items"
When the flow reads it
Then the read fails, saying the answer of "/orders" has no list at "data.items"
And the dataset "orders" still holds the orders 1001 and 1002
```

### Requirement: Pages follow in the way the flow names
The system SHALL read every page of a list by the way the flow names: a page number, an offset, a cursor in the answer, a link to the next page, or a function of the flow's own.

#### Scenario Outline: All 250 orders are read

```gherkin
Given the shop's API holds 250 orders and gives 100 at a time, its pages following by <way>
When the flow, which names <way>, reads the dataset "orders"
Then the dataset "orders" holds 250 orders

Examples:
  | way                                 |
  | a page number                       |
  | an offset                           |
  | a cursor in the answer              |
  | a link to the next page             |
  | a function of the flow's own        |
```

### Requirement: More pages than the flow knows of are never taken for the end
The system SHALL fail a read whose flow names no way pages follow, when the answer itself says there is more, saying to name one.

#### Scenario: A second page nobody named fails the read

```gherkin
Given the shop's API holds 250 orders, gives 100 at a time and names the next page in its answer's "Link" header
And the dataset "orders" holds the orders 1001 and 1002, and names no way its pages follow
When the flow reads it
Then the read fails, saying the answer has more pages and the flow names no way they follow
And the dataset "orders" still holds the orders 1001 and 1002
```

### Requirement: A page that can't be read fails the read
The system SHALL fail a read when one of its pages can't be read after its tries, naming the page and the API's status, and keep none of its pages.

#### Scenario: A broken third page keeps the orders as they were

```gherkin
Given the dataset "orders" holds 250 orders, order 1001 with the total 50
And the shop has changed order 1001, on the first page, to the total 60, and the third page answers with an error, however often it is asked
When the flow reads the dataset "orders"
Then the read fails, naming the page and the shop's status
And the dataset "orders" still holds order 1001 with the total 50
```

### Requirement: A page seen before stops the read
The system SHALL stop a read when a page, a cursor or a link comes back that the read has already followed, saying which.

#### Scenario: A cursor that never moves on

```gherkin
Given the shop's API answers each page of its orders with the same cursor
When the flow reads the dataset "orders"
Then the read fails, saying the cursor came back a second time
And the shop's API was asked for no more than 2 pages
```

### Requirement: Only what changed is asked for
The system SHALL ask the API only for records changed since the last read, less the dataset's look-back, when the flow says how the API is asked.

#### Scenario: Only order 1002 is asked for

```gherkin
Given the dataset "orders" names the parameter "updated_since" and the field "updated_at", with a look-back of 10 minutes, and its last read stopped at orders changed at 10:00
And order 1002 was changed at 10:30
When the flow reads it
Then the shop's API was asked for orders changed since 09:50
And the new version of "orders" changes order 1002 only
```

### Requirement: Only the API's "not found" means a record is gone
The system SHALL fetch one record by its id from the path the flow gives, and take only the API's own "not found" as the record being gone, never an error, an answer it can't read, or a path that finds no record at all.

#### Scenario: Order 1002 is not found and is deleted

```gherkin
Given the dataset "orders" holds order 1002, is told of changes by events that only name the order, and fetches one at "/orders/" and its id
And the shop's API answers order 1002 with "not found"
When an event names order 1002
Then the dataset "orders" no longer holds order 1002
```

#### Scenario: An error is not taken for a delete

```gherkin
Given the dataset "orders" holds order 1002, is told of changes by events that only name the order, and fetches one at "/orders/" and its id
And the shop's API answers order 1002 with an error
When an event names order 1002, and its fetch has failed
Then the event waits to be tried again
And the dataset "orders" still holds order 1002
```

#### Scenario: A mistyped path is not taken for a delete

```gherkin
Given the dataset "orders" holds the orders 1001 and 1002, is told of changes by events that only name the order, and fetches one at a path the shop's API doesn't have
When an event names order 1002, and its fetch has failed
Then the fetch says that the path for one order finds none
And the dataset "orders" still holds order 1002
```

### Requirement: A record marked as deleted is deleted
The system SHALL delete a record that the API gives with the mark the flow names for a deleted one.

#### Scenario: An archived order is deleted at the next read

```gherkin
Given the flow names the "status" "archived" as the mark of a deleted order, and the dataset "orders" holds order 1002
When the shop archives order 1002 and the flow reads the dataset "orders"
Then the dataset "orders" no longer holds order 1002
```

### Requirement: A record missing from a list is kept
The system SHALL never delete a record only because a list no longer gives it, and warn of it when a project whose flow names no path for one record is checked.

#### Scenario: Order 1002 is missing from the list and stays

```gherkin
Given the dataset "orders" reads the whole list, and holds the orders 1001 and 1002
When the shop's list gives only order 1001 and the flow reads it
Then the dataset "orders" still holds the orders 1001 and 1002
```

#### Scenario: The check warns that nothing is deleted

```gherkin
Given a flow project whose dataset "orders" reads the whole list and names no path for one order
When the developer checks the project
Then the check passes with a warning that orders missing from the list are never deleted, and how to give a path for one order
```

### Requirement: Testing the connection proves the path for one record
The system SHALL, when a connection is tested, read the first record of each list whose flow names a path for one record, and ask for that record by the path: a "not found" fails the test, saying which record and that the path is to check; an empty list is a warning that the path can't be shown to work, and the test passes.

#### Scenario: A mistyped path for one order fails the page's test

```gherkin
Given the dataset "orders" fetches one order at a path the shop's API doesn't have, and the shop's list gives order 1001
And a worker hosts the flow package, and an operator is signed in to the dashboard
When the operator presses Test connection on the page of "shop-api"
Then the page then shows the last test as failed, saying fetching record 1001 by its path answered not found
```

### Requirement: A record is written by the calls the flow gives
The system SHALL send each record a delivery holds in one call of its own: the flow's call that sets it, or its calls that create and update it. A deleted record goes to the flow's call for deleting one, and is left alone when the flow gives none.

#### Scenario: A price is set and deleted

```gherkin
Given the route "prices-to-shop" writes prices through "shop-api", with a call that sets the price of a "sku" by its id and a call that deletes it
When the route delivers a new price 135.00 for "TEA-001", then 140.00 for it, then its delete
Then the shop's API was sent the price 135.00, the price 140.00 and the delete of "TEA-001", one call each
```

#### Scenario: An order is created once, then updated

```gherkin
Given the route "orders-to-shop" writes orders through "shop-api", with a call to create one, a call to update one, and an idempotency key for a repeat
When the route delivers order 1003 as new, then its total changed to 60
Then the shop's API created order 1003 once, then updated it to the total 60
```

### Requirement: Sending a record twice does no harm
The system SHALL send a record again, after a call whose answer was lost, in the way the flow names, so the other system holds it once.

#### Scenario Outline: The answer is lost and the order is there once

```gherkin
Given the route "orders-to-shop" writes orders through "shop-api", and says a repeat does no harm by <way>
And the shop's API takes order 1003 but its answer is lost
When the route delivers order 1003 and tries again
Then the shop holds order 1003 once

Examples:
  | way                                  |
  | setting it by its id                 |
  | sending the same idempotency key     |
  | naming it by an external id          |
  | searching for it first               |
```

### Requirement: A route that doesn't say how it repeats is refused
The system SHALL refuse, when the code is loaded, a write that doesn't say how a repeat does no harm, or names a way that can't keep its calls from writing a record twice, saying why and which ways do.

#### Scenario: A create with no way to repeat is refused

```gherkin
Given a route that writes orders through "shop-api" and says nothing of repeats
When the developer checks the project
Then the check fails, saying a repeated call could create the order twice and which ways prevent it
```

#### Scenario: Setting by id doesn't make a create safe

```gherkin
Given a route that writes orders through "shop-api" with a call to create one, and says a repeat does no harm by setting it by its id
When the developer checks the project
Then the check fails, saying a create sent twice could make two orders and which ways prevent it
```

### Requirement: The API's answer decides between a refusal and another try
The system SHALL take the API's refusal of a record as that record's own, set aside with the API's message, and try again after an answer that may pass, such as "busy".

#### Scenario: A price of 0 is set aside with the shop's words

```gherkin
Given the shop's API refuses a price of 0 with "price must be above 0"
When the route "prices-to-shop" delivers 0 for "TEA-001" and 95.00 for "TEA-002"
Then the shop's API holds 95.00 for "TEA-002"
And the price of "TEA-001" is set aside, saying "price must be above 0"
```

#### Scenario: A busy shop is asked again

```gherkin
Given the shop's API answers the first call for a price that it is busy
When the route "prices-to-shop" delivers 135.00 for "TEA-001"
Then the shop's API holds 135.00 for "TEA-001"
And no price is set aside
```

### Requirement: Testing the connection asks the address
The system SHALL call each set side's address when the connection is tested, and say that the side was reached, or that it failed because the address didn't answer or refused the sign-in. Any other answer, "not found" included, counts as reached.

#### Scenario Outline: The read side's address is asked

```gherkin
Given the operator has chosen an API key for the read side of "shop-api", and the shop's address answers <answer>
When the operator tests the connection "shop-api"
Then the line for the read side says <outcome>

Examples:
  | answer                | outcome                                    |
  | with "not found"      | it was reached                             |
  | that the key is wrong | it failed, because the key was refused     |
  | nothing at all        | it failed, because it could not be reached |
```

### Requirement: A record a whole list no longer gives is asked for by its path
The system SHALL, for a list read whole whose flow gives the path of one record, ask that path for each record the list no longer gives, delete it only when the API answers "not found", and keep one the path still finds.

#### Scenario: Order 1002 is not found by its path and is deleted, order 1003 is found and kept

```gherkin
Given the dataset "orders" reads the whole list, fetches one at "/orders/" and its id, and holds the orders 1001, 1002 and 1003
And the shop's API answers order 1002 with "not found"
And the shop's list no longer gives order 1003, though its path still finds it
When the flow reads it
Then the shop's API was asked for the orders 1002 and 1003 by their path
And the dataset "orders" no longer holds order 1002
And the dataset "orders" still holds order 1003
```
