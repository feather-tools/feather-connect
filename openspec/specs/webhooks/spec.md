# webhooks Specification

## Purpose
A *webhook* is a system telling the hub about a change as it happens, such as a shop saying that
order 1001 was paid, by sending a request to the hub's address for that dataset. The code says
which datasets take webhooks and with which *secret*: a value the sending system and the hub
share, which an operator sets on the hub and which is never shown again. The sending system signs
each request with the secret, and the hub checks the signature before it keeps anything, so only
that system can send the dataset its events. What happens to an event once it is kept is the
events-and-readiness capability's. Covers R5.2, R10.6's signature and size limit, and R13.3's
webhooks.

## Requirements

### Requirement: A signed event is kept the moment it arrives
The system SHALL keep the events of a request whose signature is right at once, answer the sender within 200 ms with how many it took, and deliver them like any other event.

#### Scenario: The shop's webhook reaches the warehouse

```gherkin
Given a dataset of orders sent by the shop's webhook, delivered to the route "warehouse"
And the operator has set the webhook's secret
When the shop's webhook sends the event "evt-1" with order 1001, status "paid", signed with the secret
Then the hub answers that it took 1 event
And within 30 seconds the warehouse holds order 1001, status "paid"
```

#### Scenario: A webhook sent twice is taken once

```gherkin
Given a dataset of orders sent by the shop's webhook, delivered to the route "warehouse"
And the operator has set the webhook's secret
When the shop's webhook sends the event "evt-1" with order 1001, status "paid", signed with the secret, twice
Then the hub answers the second time that it took no event and counted 1 repeat
And within 30 seconds the warehouse holds order 1001, status "paid", written once
```

### Requirement: A request not signed with the secret is refused
The system SHALL refuse a request whose signature is missing or wrong, and keep nothing of it.

#### Scenario: A request signed with another secret is refused

```gherkin
Given a dataset of orders sent by the shop's webhook, delivered to the route "warehouse"
And the operator has set the webhook's secret
When someone sends the event "evt-1" with order 1001, status "paid", signed with another secret
Then the hub refuses it as not signed by the shop
And the inbox shows no event of orders waiting
```

#### Scenario: A request with no signature is refused

```gherkin
Given a dataset of orders sent by the shop's webhook, delivered to the route "warehouse"
And the operator has set the webhook's secret
When someone sends the event "evt-1" with order 1001, status "paid", unsigned
Then the hub refuses it as not signed by the shop
And the inbox shows no event of orders waiting
```

### Requirement: A webhook takes nothing until its secret is set
The system SHALL refuse every request to a webhook whose secret the operator has not set, and say in its log that the secret is missing.

#### Scenario: The secret is not set yet

```gherkin
Given a dataset of orders sent by the shop's webhook, delivered to the route "warehouse"
When the shop's webhook sends the event "evt-1" with order 1001, status "paid", signed with the secret
Then the hub refuses it as not signed by the shop
And the server's log says the webhook's secret is not set
```

### Requirement: Only a dataset with a webhook secret takes webhooks
The system SHALL refuse a request to a dataset whose code names no webhook secret, so events reach it only from the command line.

#### Scenario: Orders pushed from the command line take no webhook

```gherkin
Given a dataset of orders pushed by the shop as events, delivered to the route "warehouse"
When someone sends the event "evt-1" with order 1001, status "paid", unsigned
Then the hub refuses it as not signed by the shop
And the inbox shows no event of orders waiting
```

### Requirement: An oversized request is refused
The system SHALL refuse a request larger than 1 MiB before reading it whole, and keep nothing of it.

#### Scenario: A request of 2 MiB is refused

```gherkin
Given a dataset of orders sent by the shop's webhook, delivered to the route "warehouse"
And the operator has set the webhook's secret
When the shop's webhook sends 2 MiB of events, signed with the secret
Then the hub refuses it as too large
And the inbox shows no event of orders waiting
```

### Requirement: An event the hub cannot take refuses the whole request
The system SHALL refuse a signed request that holds an event it cannot take, naming the event by its place in the request, and keep none of the request's events.

#### Scenario: The second event has no id

```gherkin
Given a dataset of orders sent by the shop's webhook, delivered to the route "warehouse"
And the operator has set the webhook's secret
When the shop's webhook sends order 1001 with the id "evt-1" and order 1002 with no id, signed with the secret
Then the hub refuses it, saying event 2 has no id
And the inbox shows no event of orders waiting
```
