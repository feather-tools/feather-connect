# deliveries

## ADDED Requirements

### Requirement: A version whose stored records are gone is marked lost
The system SHALL check that a version's stored records are all there before a delivery sends it or a read uses it, and mark a version missing any of them lost, with its deliveries, each saying what to do instead of sending part of it. This can happen after a database restore that left some of the stored records out.

#### Scenario: Version 1's delivery is lost after a restore

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the stored records of version 1 are gone, as after a database restore
When the user delivers to the warehouse
Then the delivery of version 1 is lost, saying its orders come again only when they change at the source
And the warehouse holds no posting of orders 1001, 1002 and 1003
```
