## MODIFIED Requirements

### Requirement: An event that names a record fetches it as it is now
The system SHALL fetch the current record of each key that trigger events name, once per key however many events named it, and deliver what it fetched; a record the source no longer has is deleted. An event that sends the whole record, or says it was deleted, to a dataset whose source fetches is taken by its key alone and fetched the same way: the rest is dropped, never stored; only an event with no key to be found, or whose key and record's key differ, is refused.

#### Scenario: Order 1001 is fetched once

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop's system holds order 1001, status "shipped"
When the shop sends ten events naming order 1001 at once
Then within 30 seconds the warehouse holds order 1001, status "shipped"
And the shop's system was asked for order 1001 once
```

#### Scenario: Order 1001 sent whole is fetched as it is now

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the shop's system holds order 1001, status "shipped"
When the shop sends order 1001 whole, status "paid"
Then within 30 seconds the warehouse holds order 1001, status "shipped"
```

#### Scenario: An order the shop no longer has is deleted

```gherkin
Given a dataset of orders whose events only name the order, delivered to the route "warehouse"
And the warehouse holds order 1001, which the shop's system no longer has
When the shop sends an event naming order 1001
Then within 30 seconds order 1001 is deleted at the warehouse
```
