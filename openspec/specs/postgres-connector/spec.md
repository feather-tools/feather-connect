# postgres-connector Specification

## Purpose
The built-in *Postgres connector package* reads from and writes to a Postgres database outside
Feather Connect. A developer reads a table, or the rows a query gives, by naming it with its key
and how change is found: by a column that grows with each change, or by reading everything each
time. A route writes rows into a table by key, replaces one slice of a table, or appends rows.
Every write keeps a *record of changes*, a table in the operator's database that holds each change
and the row as it was before, written with the rows themselves, so a delivery can be reversed for
30 days. While a delivery that replaces a slice runs, someone reading the table can see that slice
part written. The operator gives the read side and the write side their own database user, so
reads can't change data. The examples use a shop's database with an orders table, keyed by the
order's number. Covers R13.3 (a relational database) and R13.14 for this package.

## Requirements

### Requirement: A table is read by the changes since the last read
The system SHALL read the rows of a table whose change column is at or after where the last read stopped, less the dataset's look-back, so a row committed late is still read.

#### Scenario: Both orders are read the first time

```gherkin
Given the shop's database has the orders 1001 and 1002
When the developer declares the dataset "orders" reading the table "orders" through "shop-db", keyed by "order_id", its changes found by "updated_at", and the flow reads it
Then the dataset "orders" holds the orders 1001 and 1002
```

#### Scenario: Order 1003, committed late, is read

```gherkin
Given the dataset "orders" has a look-back of 10 minutes, and its last read stopped at orders changed at 10:00
When order 1003 is committed after that read with the change time 09:55, and the flow reads it again
Then the new version of "orders" adds order 1003
```

### Requirement: A table without a change column is read whole
The system SHALL read every row of a table that a dataset reads by full reads, each time it reads.

#### Scenario: The orders are read whole each time

```gherkin
Given the shop's table "orders" has no change column, and holds the orders 1001 and 1002
When the developer declares the dataset "orders" reading the whole table "orders" through "shop-db", keyed by "order_id", and the flow reads it twice
Then each read of "orders" reads the orders 1001 and 1002
```

### Requirement: The rows a query gives are read as a dataset
The system SHALL read, for a dataset that names a query, the rows the query gives, by changes since the last read or whole.

#### Scenario: Only the paid order is read

```gherkin
Given the shop's database has order 1001 paid and order 1002 waiting for payment
When the developer declares the dataset "paid-orders" reading the query of the orders that are paid through "shop-db", keyed by "order_id", and the flow reads it
Then the dataset "paid-orders" holds order 1001 only
```

### Requirement: Rows are written into a table by key
The system SHALL write each record a delivery sends into the route's table by its key, adding the row, or changing the one already there.

#### Scenario: Order 1002 is changed in place

```gherkin
Given the route "order-copy" writes the dataset "orders" into the shop's table "order_copy" by "order_id", which holds order 1002 with the total 50
When a delivery of "order-copy" sends order 1001, and order 1002 with the total 60
Then the shop's table "order_copy" holds order 1001, and one row for order 1002, its total 60
```

### Requirement: A delete removes, keeps or marks the row, as the flow chose
The system SHALL, for a record deleted from the dataset, remove its row, leave it as it is, or mark it with the time of the delivery in a column the flow names, as the flow chose for the route.

#### Scenario Outline: Order 1002's delete is written as the flow chose

```gherkin
Given the route "order-copy" writes into the shop's table "order_copy", which holds the orders 1001 and 1002, its deletes set to <choice>
When order 1002 is deleted from the dataset "orders", and the route delivers it
Then the shop's table "order_copy" <outcome>

Examples:
  | choice                  | outcome                                                        |
  | remove the row          | holds order 1001 only                                          |
  | leave the row           | still holds the orders 1001 and 1002                           |
  | mark it in "deleted_at" | holds order 1002 with the time of the delivery in "deleted_at" |
```

### Requirement: A slice of a table is replaced by the slice's records
The system SHALL, for a route that replaces slices, make the slice's rows in the table exactly the slice's records, leaving the table's other slices as they were.

#### Scenario: The north store's orders replace the ones in the table

```gherkin
Given the dataset "orders" is sliced by store, and the shop's table "order_copy" holds the orders 1001 and 1003 of the store "north" and order 2001 of the store "south"
When the route "order-copy", which replaces slices, delivers the slice "north" with the orders 1001 and 1002
Then the shop's table "order_copy" holds the orders 1001 and 1002 of the store "north", and order 2001 of the store "south"
```

### Requirement: Rows are appended, each change a new row
The system SHALL, for a route that appends, add a row for each record a delivery sends, never changing a row already there.

#### Scenario: Both totals of order 1002 are kept

```gherkin
Given the route "order-log" appends the dataset "orders" to the shop's table "order_log", which holds order 1002 with the total 50
When a delivery of "order-log" sends order 1002 with the total 60
Then the shop's table "order_log" holds two rows for order 1002, with the totals 50 and 60
```

### Requirement: A delivery written to Postgres can be reversed for 30 days
The system SHALL undo, when an operator reverses a delivery of a route that writes to Postgres in the last 30 days, what the delivery wrote: a row it added is removed, and a row it changed or removed is put back as it was. An older delivery's reverse fails and changes nothing.

#### Scenario: Order 1002 gets its total of 50 back

```gherkin
Given a delivery of "order-copy" changed the total of order 1002 from 50 to 60 and added order 1003
When the operator reverses that delivery, giving the reason "wrong price list"
Then the shop's table "order_copy" holds order 1002 with the total 50, and no order 1003
```

#### Scenario: A delivery 31 days old can't be reversed

```gherkin
Given a delivery of "order-copy" changed the total of order 1002 from 50 to 60, 31 days ago
When the operator reverses that delivery, giving the reason "wrong price list"
Then the reverse fails, saying the record of changes no longer holds that delivery
And the shop's table "order_copy" holds order 1002 with the total 60
```

### Requirement: A missing record of changes stops a delivery before it writes
The system SHALL fail a delivery's block, writing none of its rows, when the record of changes is missing from the database, saying so and how to create it.

#### Scenario: Order 1001 waits for the record of changes

```gherkin
Given the record of changes of "shop-db" has not been created
When a delivery of "order-copy" sends order 1001
Then the delivery fails, saying the record of changes is missing and how to create it
And the shop's table "order_copy" holds no order 1001
```

### Requirement: Testing the connection checks the record of changes
The system SHALL check, when a Postgres connection is tested, that each operation can write the record of changes, keeping nothing it wrote.

#### Scenario: Every operation is checked without writing

```gherkin
Given both sides of "shop-db" have been set with users the shop's database accepts, and its record of changes has been created
When the operator tests the connection "shop-db"
Then the test says OK, with the operations "upsert", "replace_slice" and "append" checked without writing
And the shop's record of changes is empty
```

#### Scenario: A missing record of changes is named in the test

```gherkin
Given both sides of "shop-db" have been set, and its record of changes has not been created
When the operator tests the connection "shop-db"
Then the line for the operation "upsert" says it failed, because the record of changes is missing, and how to create it
```

### Requirement: The connection uses TLS unless the operator turns it off
The system SHALL connect to the database over TLS, checking the database's certificate against its host's name, unless the operator sets the connection's TLS mode to require TLS without that check, or to no TLS.

#### Scenario Outline: A database without TLS signs in only with TLS turned off

```gherkin
Given the shop's database offers no TLS, and the TLS mode of both sides of "shop-db" is <mode>
When the operator tests the connection "shop-db"
Then the line for the read side says <outcome>

Examples:
  | mode                              | outcome                                          |
  | not set                           | it failed, because the database offers no TLS    |
  | set to TLS without the check      | it failed, because the database offers no TLS    |
  | set to none                       | it signed in                                     |
```

### Requirement: A table a side may not use is named
The system SHALL fail a read or a delivery that the database user of its side may not make, saying which table and what the user may not do.

#### Scenario: The read user may not read the orders

```gherkin
Given the read side's user of "shop-db" may not read the shop's table "orders"
When the flow reads the dataset "orders"
Then the read fails, saying the read side may not read the table "orders"
```

### Requirement: A row is read again by its key
The system SHALL read the current row of a record from its table when an event only names the record, and delete the record when the table no longer has that row.

#### Scenario: Order 1002 is read as it is now

```gherkin
Given the dataset "orders" is told of changes by events that only name the order, and reads each from the shop's table "orders"
And the shop's table "orders" holds order 1002 with the total 60
When an event names order 1002
Then the dataset "orders" comes to hold order 1002 with the total 60
```

#### Scenario: Order 1002 is no longer in the table

```gherkin
Given the dataset "orders" is told of changes by events that only name the order, and reads each from the shop's table "orders"
And the dataset "orders" holds order 1002, which was then removed from the shop's table
When an event names order 1002
Then order 1002 comes to be deleted from the dataset "orders"
```
