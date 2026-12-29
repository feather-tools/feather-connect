# Record Sync

## MODIFIED Requirements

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
