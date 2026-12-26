# Stored Data

## ADDED Requirements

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
