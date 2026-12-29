# record-sync Specification

## Purpose
An operator can bring records over now, by their ids, without waiting for the next event or comparison. A sync
by id asks the source for each record as it is now. The hub then stores what changed and sends it to the routes.
A force push sends a record that hasn't changed again. Both work from the dashboard, the command line and the
API, for an operator or an administrator, and go ahead of scheduled work. For now they work on a dataset that
takes events and whose source can fetch a record by its id.

## Requirements

### Requirement: Sync records by id
The system SHALL ask the source for each id the user gives, up to 100 at a time, and answer each id: changed and sent, with the routes it went to, or no change. The audit log keeps who synced which ids.

#### Scenario: Order 1001 changed reaches the routes

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", and the shop's system now has it as "shipped"
When the user syncs order 1001 on the dataset's page
Then order 1001 is answered "changed and sent", to the warehouse and the crm
And the warehouse holds order 1001, status "shipped"
And the audit log keeps who synced order 1001
```

#### Scenario: Order 1001 unchanged is not sent

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", as the shop's system does
When the user syncs order 1001 on the dataset's page
Then order 1001 is answered "no change"
And nothing more is sent to the warehouse
```

### Requirement: A record the source no longer has
The system SHALL answer "not found" for an id the source doesn't have. When the hub held that record, it is deleted now, as the source said, and the deletion goes to the routes.

#### Scenario: Order 1001, gone from the shop, is deleted

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", which the shop's system no longer has
When the user syncs order 1001 on the dataset's page
Then order 1001 is answered "not found", now deleted because the hub held it
And the warehouse no longer holds order 1001
```

#### Scenario: Order 1001, never held, changes nothing

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And neither the hub nor the shop's system has order 1001
When the user syncs order 1001 on the dataset's page
Then order 1001 is answered "not found"
And nothing is sent to the warehouse
```

### Requirement: An id the source can't answer yet
The system SHALL show an id whose source fails as waiting, with why, and keep trying it as an event is tried. An error never deletes a record.

#### Scenario: Order 1001 waits while the shop's system fails

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", and the shop's system fails when asked for it
When the user syncs order 1001 on the dataset's page
Then order 1001 is answered "waiting", saying the source failed and it is tried again
And the warehouse still holds order 1001, status "paid"
```

### Requirement: At most 100 ids at a time
The system SHALL refuse a sync of more than 100 ids, saying to split the list, and store nothing of it.

#### Scenario: 101 orders are refused

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
When the user syncs the orders 1001 to 1101 on the dataset's page
Then the sync is refused, saying to give at most 100 ids and split the list
And the dataset has no sync
```

### Requirement: Force push
The system SHALL send a record found unchanged again, when the user asks for a force push and gives a reason, to every route of the dataset unless the user leaves some out. A record that changed goes to every route, as any change does. The audit log keeps the reason.

#### Scenario: Order 1001 is sent again to the warehouse only

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", as the shop's system does
When the user force pushes order 1001 to the warehouse only, because "the warehouse lost it"
Then order 1001 is answered "no change", sent again to the warehouse
And the warehouse is sent order 1001 again, and the crm is not
And the audit log keeps the force push with its reason
```

#### Scenario: A force push without a reason is refused

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
When the user force pushes order 1001 without a reason
Then the sync is refused, saying a force push needs a reason
And the dataset has no sync
```

### Requirement: A force push keeps the routes' approval rules
The system SHALL pass a force-pushed record through each route's approval rules, as any change.

#### Scenario: Order 1001 waits for approval on the warehouse

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm", where the warehouse's rules hold any order for approval
And the hub holds order 1001, status "paid", as the shop's system does
When the user force pushes order 1001 to the warehouse, because "the warehouse lost it"
Then order 1001 waits for approval on the warehouse, and the warehouse is not sent it yet
```

### Requirement: The answer says what waits on a paused route
The system SHALL name, in an id's answer, each paused route where what was synced waits, and until when.

#### Scenario: Order 1001 waits on the paused warehouse

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", and the shop's system now has it as "shipped"
And the route "warehouse" is paused
When the user syncs order 1001 on the dataset's page
Then order 1001 is answered "changed and sent", to the crm, and waiting on the paused warehouse
```

### Requirement: Sync from the command line and the API
The system SHALL let a user sync records by id, with or without a force push, from the command line and through the API, with the same answers as on the dashboard.

#### Scenario: Order 1001 synced from the command line

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", and the shop's system now has it as "shipped"
When the user syncs order 1001 with the command line
Then the command answers order 1001 "changed and sent", to the warehouse and the crm
```

#### Scenario: Order 1001 synced through the API

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", and the shop's system now has it as "shipped"
When a program syncs order 1001 through the API with an operator's token
Then the API answers order 1001 "changed and sent", to the warehouse and the crm
```

### Requirement: Only where the source can fetch by id
The system SHALL offer a sync only on a dataset whose source can fetch a record by its id and that takes events: one fed by events, or a polled one that also takes webhooks or a full comparison. It refuses it elsewhere, saying why.

#### Scenario: Orders read by their change time can't be synced yet

```gherkin
Given a dataset of orders read by their change time, delivered to the route "warehouse"
When a program syncs order 1001 through the API with an operator's token
Then the sync is refused, saying it needs a dataset fed by events whose source fetches by id
```

#### Scenario: Orders polled and pushed can be synced

```gherkin
Given a dataset of orders polled from the shop, which also takes the shop's webhook, delivered to the route "warehouse"
And the hub holds order 1001, status "paid", and the shop's system now has it as "shipped"
When the user syncs order 1001 on the dataset's page
Then order 1001 is answered "changed and sent", to the warehouse
```

### Requirement: Who may sync
The system SHALL let only operators and administrators sync records or force push them. A viewer is refused, and the refusal is kept in the audit log.

#### Scenario: A viewer can't sync order 1001

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
When a viewer syncs order 1001 through the API
Then the sync is refused, as the viewer may not sync records
And the audit log keeps the refusal
```

### Requirement: See earlier syncs
The system SHALL list a dataset's recent syncs, who asked and what they found, each leading back to its answers.

#### Scenario: Yesterday's sync of order 1001 is listed

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the user synced order 1001, which was answered "changed and sent"
When the user opens the dataset's syncs
Then the sync of order 1001 is listed, by the user, with one changed
And it leads to order 1001's answer
```

### Requirement: A sync sent again runs once
The system SHALL make no second sync when the same sync is sent again, as a reload of the page or a program's retry does.

#### Scenario: Order 1001's sync sent again

```gherkin
Given a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes "warehouse" and "crm"
And the hub holds order 1001, status "paid", and the shop's system now has it as "shipped"
When the user's sync of order 1001 is sent twice, as a reload of the page would
Then the dataset has one sync of order 1001
```
