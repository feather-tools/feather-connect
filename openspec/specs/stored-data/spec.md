# stored-data Specification

## Purpose
A flow reads records from a source into a dataset, such as a shop's orders. A dataset is split
into slices, such as one shop's orders of one day, and each slice is named in business words
("Shop 12 · 18 Oct 2026"). Each read of a slice is kept as a version of it, which counts only
once the whole read is in. A version keeps only the records that changed since the hub last saw
them, so nothing unchanged is ever sent on again. Anyone signed in sees what is kept on the
dashboard's Data pages, personal fields masked: the datasets, a slice's versions, two versions
compared, and one record followed to the routes that sent it. A developer can also read records into
a dataset, and follow them, from the command line.

## Requirements

### Requirement: Each read is kept as a version of its slice
The system SHALL keep each read of a slice as the slice's next version, whether it was a complete read or changes only, and say how many records were read and how many of them were added, changed or unchanged; records found deleted are counted beside them.

#### Scenario: The first read of a slice adds every record

```gherkin
Given a dataset of orders, split by shop and by day
When the user reads orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
Then the slice "Shop 12 · 18 Oct 2026" has 1 version
And version 1 counts 3 records read: 3 added, 0 changed, 0 deleted and 0 unchanged
```

### Requirement: Unchanged records are left out
The system SHALL keep in a version only the records that changed since the hub last saw them.

#### Scenario: Only the changed order is kept

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user reads the same three orders again, with order 1002's amount changed
Then version 2 counts 3 records read: 0 added, 1 changed, 0 deleted and 2 unchanged
And version 2 holds order 1002 only
```

#### Scenario: A read that changes nothing adds no version

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user reads the same three orders again, unchanged
Then the user is told nothing changed
And the slice "Shop 12 · 18 Oct 2026" has 1 version
```

### Requirement: The last copy of a record counts
The system SHALL keep the last copy when one read holds a record more than once.

#### Scenario: The later copy of an order is the one kept

```gherkin
Given a dataset of orders, split by shop and by day
When the user reads order 1001 of shop 12, ordered on 18 Oct 2026, twice in one read, first with an amount of 10.00, then of 12.00
Then following order 1001 shows an amount of 12.00
```

### Requirement: A complete read finds the records deleted at the source
The system SHALL mark as deleted the records that a complete read of a slice, one that returns every record of the slice, no longer returns.

#### Scenario: An order missing from a complete read is deleted

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user reads that slice in full, and it returns orders 1001 and 1002 only
Then version 2 is a complete read
And version 2 counts 2 records read: 0 added, 0 changed, 1 deleted and 2 unchanged
And following order 1003 shows it was removed at the source
```

### Requirement: An empty complete read is refused
The system SHALL refuse a complete read that returns nothing, so an empty answer cannot empty a slice, unless the dataset allows an empty slice.

#### Scenario: A complete read that returns nothing is refused

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user reads that slice in full, and it returns no orders
Then the read is refused, and the user is told the slice would be emptied
And the slice "Shop 12 · 18 Oct 2026" has 1 version
```

#### Scenario: A dataset that allows an empty slice is emptied

```gherkin
Given a dataset of orders, split by shop and by day, that allows an empty slice
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user reads that slice in full, and it returns no orders
Then version 2 counts 0 records read: 0 added, 0 changed, 3 deleted and 0 unchanged
```

### Requirement: A record that moves to another slice is an update
The system SHALL keep a record that is read in another slice than before as a change in the new slice only, never as a delete and a new record.

#### Scenario: An order whose date was edited moves to the new day

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
When the user reads order 1002 again, now ordered on 19 Oct 2026
Then the slice "Shop 12 · 19 Oct 2026" has 1 version
And its version 1 counts 1 record read: 0 added, 1 changed, 0 deleted and 0 unchanged
And following order 1002 shows it in the slice "Shop 12 · 19 Oct 2026"
And the slice "Shop 12 · 18 Oct 2026" has 1 version
```

### Requirement: Follow a record by its key
The system SHALL show one record by its key: its content, the slice it is in, the version that last changed it, and whether it is still at the source.

#### Scenario: Following an order shows what last changed it

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has read order 1002 again, with its amount changed to 12.00
When the user follows order 1002
Then it shows an amount of 12.00, in the slice "Shop 12 · 18 Oct 2026"
And it was last changed by version 2
```

### Requirement: See a record as it was at an earlier commit
The system SHALL give every sealed version of a dataset the dataset's next commit number, and show a record as it was at any commit number still kept.

#### Scenario: An order as it was at commit 1

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, each for 10.00
And the user has read order 1002 again, with its amount changed to 12.00
When the user follows order 1002 as of commit 1
Then it shows an amount of 10.00
And version 1 is commit 1, and version 2 is commit 2
```

### Requirement: A row read again inside the look-back is taken once
The system SHALL deliver once a row that becomes visible late, inside the dataset's look-back, while rows read again unchanged are left out.

#### Scenario: Order 1003 turns up late

```gherkin
Given a dataset of orders read by their change time, with a look-back of 1 hour, delivered to the route "warehouse"
And the user has read orders 1001 and 1002, and they reached the warehouse
When order 1003 becomes visible with a change time before order 1002's, and the user reads the orders again
Then the warehouse holds order 1003, written once
And orders 1001 and 1002 were written once each
```

### Requirement: The Data pages show what is kept
The system SHALL show anyone signed in each dataset with its flow, how many slices it has, its last version and when it last changed, and a dataset's slices by the words the business knows them by, each with its version and its number of records.

#### Scenario: The orders of shop 12 listed

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And a viewer is signed in to the dashboard
When the viewer opens the Data page
Then it lists the orders with 1 slice
When the viewer opens the orders from there
Then the page of the orders lists the slice "Shop 12 · 18 Oct 2026", at version 1, with 3 records
```

### Requirement: A slice's versions on a page
The system SHALL list a slice's versions, newest first, with what each added, changed and deleted.

#### Scenario: The version that changed one order

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has read the same three orders again, with order 1002's amount changed
And a viewer is signed in to the dashboard
When the viewer opens the versions of the slice "Shop 12 · 18 Oct 2026"
Then the page lists version 2 with 1 changed, then version 1 with 3 added
```

### Requirement: Two versions compared
The system SHALL show what differs between two versions of a slice, record by record and field by field, and say so when a version's records are no longer kept.

#### Scenario: Order 1002's amount changed

```gherkin
Given a dataset of orders, split by shop and by day
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026, each for 10.00
And the user has read order 1002 again, with its amount changed to 12.00
And a viewer is signed in to the dashboard
When the viewer compares version 1 with version 2 of the slice "Shop 12 · 18 Oct 2026"
Then the page shows the amount of order 1002 changed from 10.00 to 12.00, and no other order
```

### Requirement: Personal fields stay hidden
The system SHALL hide the value of each field marked personal wherever a page shows a record, and still say that it changed.

#### Scenario: A customer's name is on no page

```gherkin
Given a dataset of orders, split by shop and by day, whose customer is personal
And the user has read order 1002 for the customer "Asha Rao", then again for "Ravi Menon"
And a viewer is signed in to the dashboard
When the viewer compares version 1 with version 2 of that slice
Then the page shows the customer of order 1002 changed, both values hidden
When the viewer follows order 1002 on the Data pages
Then the page shows order 1002 with its customer hidden
```

### Requirement: A record's history and its routes on one page
The system SHALL list, for a record found by its key, each version that changed it and what came of it on each route.

#### Scenario: Order 1002 followed to the warehouse

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has read the same three orders again, with order 1002's amount changed
And the user has delivered to the warehouse
And a viewer is signed in to the dashboard
When the viewer follows order 1002 on the Data pages
Then the page shows order 1002 changed by version 2 and added by version 1
And it shows it applied at the warehouse
```

#### Scenario: An order nobody has

```gherkin
Given a dataset of orders, split by shop and by day
And a viewer is signed in to the dashboard
When the viewer follows order 9999 on the Data pages
Then the viewer is told the orders have no record 9999
```

### Requirement: A hand-run read is refused for data a flow reads
The system SHALL refuse a developer's read of a file into a dataset that any flow reads, and say to run the flow instead.

#### Scenario: The orders are read by a flow

```gherkin
Given a dataset of orders, read by the flow "orders-sync"
When the user reads a file of orders into it
Then the read is refused, and the user is told the flow "orders-sync" reads the orders and to run it instead
And nothing of it is kept
```

### Requirement: A record's page tells an operator why it failed on a route
The system SHALL show an operator, beside how a record stands on a route, why its delivery failed, is being tried again, or why the destination refused it. A viewer sees how it stands, without why.

#### Scenario: Order 1002's failed delivery explained to an operator

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And an operator is signed in to the dashboard
When the operator follows order 1002 on the Data pages
Then it shows order 1002 failed at the warehouse, saying "the warehouse failed the slice"
```

#### Scenario: A viewer sees only that order 1002 failed

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the warehouse fails every delivery of "Shop 12 · 18 Oct 2026"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the user has delivered to the warehouse
And a viewer is signed in to the dashboard
When the viewer follows order 1002 on the Data pages
Then it shows order 1002 failed at the warehouse, without saying why
```
