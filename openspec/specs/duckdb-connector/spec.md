# duckdb-connector Specification

## Purpose
The built-in *DuckDB connector package* keeps a flow's data in DuckDB, a database for reports and
analysis that lives in one file, or in MotherDuck, the same database run as a cloud service, and
reads it back. The operator chooses which in the connection's settings: a file on the worker's
machine, or a MotherDuck database with its access token. A route writes rows into a table by key,
replaces one slice of a table, or appends rows. Every write keeps a *record of changes*, a table in
the same database that holds each change and the row as it was before, so a delivery can be
reversed for 30 days. Only one program at a time can write a DuckDB file, so the file is open only
while a block of rows is written or a read takes its rows out, and a busy file is waited for. The
operator creates the file, its tables and its record of changes. The examples use a shop's file with
an orders table, keyed by the order's number, and the till's file, where the orders are read from. Covers R13.3 (an embedded analytics database) and
R13.14 for this package.

## Requirements

### Requirement: Rows are written into a DuckDB table by key
The system SHALL write each record a delivery sends into the route's table by its key, adding the row, or changing the one already there, whether or not the table has an index on the key.

#### Scenario: Order 1002 is changed in place in the file

```gherkin
Given the route "order-copy" writes the dataset "orders" into the table "order_copy" of the shop's file by "order_id", which holds order 1002 with the total 50
When a delivery of "order-copy" sends the file order 1001, and order 1002 with the total 60
Then the table "order_copy" of the shop's file holds order 1001, and one row for order 1002, its total 60
```

### Requirement: A delete removes, keeps or marks the DuckDB row, as the flow chose
The system SHALL, for a record deleted from the dataset, remove its row, leave it as it is, or mark it with the time of the delivery in a column the flow names, as the flow chose for the route.

#### Scenario Outline: Order 1002's delete is written to the file as the flow chose

```gherkin
Given the route "order-copy" writes into the table "order_copy" of the shop's file, which holds the orders 1001 and 1002, its deletes set to <choice>
When order 1002 is deleted from the dataset "orders", and the route delivers it to the file
Then the table "order_copy" of the shop's file <outcome>

Examples:
  | choice                  | outcome                                                        |
  | remove the row          | holds order 1001 only                                          |
  | leave the row           | still holds the orders 1001 and 1002                           |
  | mark it in "deleted_at" | holds order 1002 with the time of the delivery in "deleted_at" |
```

### Requirement: A slice of a DuckDB table is replaced by the slice's records
The system SHALL, for a route that replaces slices, make the slice's rows in the table exactly the slice's records, leaving the table's other slices as they were.

#### Scenario: The north store's orders replace the ones in the file

```gherkin
Given the dataset "orders" is sliced by store, and the table "order_copy" of the shop's file holds the orders 1001 and 1003 of the store "north" and order 2001 of the store "south"
When the route "order-copy", which replaces slices, delivers to the file the slice "north" with the orders 1001 and 1002
Then the table "order_copy" of the shop's file holds the orders 1001 and 1002 of the store "north", and order 2001 of the store "south"
```

### Requirement: Rows are appended to a DuckDB table, each change a new row
The system SHALL, for a route that appends, add a row for each record a delivery sends, never changing a row already there.

#### Scenario: Both totals of order 1002 are kept in the file

```gherkin
Given the route "order-log" appends the dataset "orders" to the table "order_log" of the shop's file, which holds order 1002 with the total 50
When a delivery of "order-log" sends the file order 1002 with the total 60
Then the table "order_log" of the shop's file holds two rows for order 1002, with the totals 50 and 60
```

### Requirement: A delivery written to DuckDB can be reversed for 30 days
The system SHALL undo, when an operator reverses a delivery of a route that writes to DuckDB in the last 30 days, what the delivery wrote: a row it added is removed, and a row it changed or removed is put back as it was. An older delivery's reverse fails and changes nothing.

#### Scenario: Order 1002 gets its total of 50 back in the file

```gherkin
Given a delivery of "order-copy" to the shop's file changed the total of order 1002 from 50 to 60 and added order 1003
When the operator reverses that delivery to the file, giving the reason "wrong price list"
Then the table "order_copy" of the shop's file holds order 1002 with the total 50, and no order 1003
```

#### Scenario: A delivery to the file 31 days old can't be reversed

```gherkin
Given a delivery of "order-copy" to the shop's file changed the total of order 1002 from 50 to 60, 31 days ago
When the operator reverses that delivery to the file, giving the reason "wrong price list"
Then the reverse at the file fails, saying the record of changes no longer holds that delivery
And the table "order_copy" of the shop's file holds order 1002 with the total 60
```

### Requirement: A DuckDB table is read by the changes since the last read, or whole
The system SHALL read, for a dataset that names a table, the rows whose change column is at or after where the last read stopped, less the dataset's look-back, or every row when the dataset names no change column.

#### Scenario: Orders one flow wrote to the file are read back by another

```gherkin
Given a delivery of "order-copy" wrote the orders 1001 and 1002 into the table "order_copy" of the shop's file
When the developer declares the dataset "reported-orders" reading that table through "shop-file", keyed by "order_id", its changes found by "updated_at", and the flow reads it
Then the dataset "reported-orders" holds the orders 1001 and 1002
```

#### Scenario: Order 1003, written late to the file, is read

```gherkin
Given the dataset "reported-orders" has a look-back of 10 minutes, and its last read of the file stopped at orders changed at 10:00
When order 1003 is written to the file after that read with the change time 09:55, and the flow reads the file again
Then the new version of "reported-orders" adds order 1003
```

### Requirement: The rows a DuckDB query gives are read as a dataset
The system SHALL read, for a dataset that names a query, the rows the query gives, by changes since the last read or whole.

#### Scenario: Each store's total is read from the file

```gherkin
Given the shop's file has the orders 1001 of 10 and 1002 of 20 in the store "north", and order 2001 of 30 in the store "south"
When the developer declares the dataset "store-totals" reading the query of the total per store through "shop-file", keyed by "store", and the flow reads it
Then the dataset "store-totals" holds "north" with 30 and "south" with 30
```

### Requirement: A row of a DuckDB table is read again by its key
The system SHALL read the current row of a record from its DuckDB table when an event only names the record, and delete the record when the table no longer has that row.

#### Scenario: Order 1002 is read from the file as it is now

```gherkin
Given the dataset "orders" is told of changes by events that only name the order, and reads each from the table "orders" of the till's file
And the table "orders" of the till's file holds order 1002 with the total 60
When an event names order 1002
Then the dataset "orders" comes to hold order 1002 with the total 60
```

#### Scenario: Order 1002 is no longer in the file

```gherkin
Given the dataset "orders" is told of changes by events that only name the order, and reads each from the table "orders" of the till's file
And the dataset "orders" holds order 1002, which was then removed from the till's file
When an event names order 1002
Then order 1002 comes to be deleted from the dataset "orders"
```

### Requirement: A busy file is waited for, and named
The system SHALL, when another program has the DuckDB file open, write nothing, say that the file is busy and, when the worker can see it, which program holds it, and try the delivery again.

#### Scenario: A delivery waits until the report program closes the file

```gherkin
Given a report program has the shop's file open
When a delivery of "order-copy" sends the busy file order 1001
Then the delivery is tried again later, saying the file is busy and which program holds it
And once the report program has closed the file, the table "order_copy" of the shop's file holds order 1001
```

### Requirement: A missing file is never made
The system SHALL fail a read or a delivery whose DuckDB file is not on the worker's machine, naming the file and the machine, and make no file.

#### Scenario: Order 1001 is not written to a new, empty file

```gherkin
Given the shop's file is not on the worker's machine
When a delivery of "order-copy" sends the missing file order 1001
Then the delivery to the file fails, naming the file and the worker's machine
And there is still no file
```

### Requirement: A missing record of changes stops a delivery to DuckDB before it writes
The system SHALL fail a delivery's block, writing none of its rows, when the record of changes is missing from the database, saying so and how to create it.

#### Scenario: Order 1001 waits for the file's record of changes

```gherkin
Given the record of changes of "shop-file" has not been created
When a delivery of "order-copy" sends the file order 1001
Then the delivery to the file fails, saying the record of changes is missing and how to create it
And the table "order_copy" of the shop's file holds no order 1001
```

### Requirement: Testing a DuckDB connection opens the database and checks the record of changes
The system SHALL check, when a DuckDB connection is tested, that each side opens the database and that each operation can write the record of changes, keeping nothing it wrote.

#### Scenario: Every operation on the file is checked without writing

```gherkin
Given both sides of "shop-file" are set to the shop's file, and its record of changes has been created
When the operator tests the connection "shop-file"
Then the test of the file says OK, with the operations "upsert", "replace_slice" and "append" checked without writing
And the record of changes in the shop's file is empty
```

#### Scenario: A missing record of changes is named in the test of the file

```gherkin
Given both sides of "shop-file" are set to the shop's file, and its record of changes has not been created
When the operator tests the connection "shop-file"
Then the line for the operation "upsert" says it failed, because the record of changes is missing, and how to create it
```

### Requirement: The connection's settings choose a file or MotherDuck
The system SHALL use a MotherDuck database when the connection names one, signing in with the side's access token, and a file otherwise. A MotherDuck database without its token is refused before anything is called.

#### Scenario: A MotherDuck database without its token is refused

```gherkin
Given both sides of "shop-file" name the MotherDuck database "shop", and no access token is set
When the operator tests the connection "shop-file"
Then the lines for both sides say they failed, because MotherDuck needs an access token
```
