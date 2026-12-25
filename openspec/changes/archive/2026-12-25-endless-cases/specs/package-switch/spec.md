# Package Switch

## MODIFIED Requirements

### Requirement: Flows keep their switch across versions
The system SHALL keep each flow on or off across a switch, start a flow new in the version off, and stop a flow the version no longer has, cancelling its runs not yet started.

#### Scenario: A new flow starts off, the others keep their switch

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.orders-sync" on
And the operator has installed "shop-flows 1.3", which adds the flow "shop-flows.stock-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the catalog of "staging" lists the flow "shop-flows.orders-sync" of "shop-flows 1.3", switched on
And the catalog of "staging" lists the flow "shop-flows.stock-sync" of "shop-flows 1.3", switched off
```

#### Scenario: A flow the version no longer has stops

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.returns-sync" on
And a run of the flow "shop-flows.returns-sync" on "shop-flows 1.2" is queued
And the operator has installed "shop-flows 1.3", which no longer has the flow "shop-flows.returns-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the catalog of "staging" no longer lists the flow "shop-flows.returns-sync"
And the queued run of "shop-flows.returns-sync" is cancelled
```

## ADDED Requirements

### Requirement: Deliveries waiting when their flow leaves are not left waiting
The system SHALL send the deliveries still waiting of a flow the version no longer has with the new version, in order, when it still has their route, and otherwise skip them, saying why.

#### Scenario: The new version sends a delivery the old flow left waiting

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.returns-sync" on
And a delivery of the flow "shop-flows.returns-sync" on "shop-flows 1.2" is waiting to be sent
And the operator has installed "shop-flows 1.3", whose flow "shop-flows.refunds-sync" takes over the route of "shop-flows.returns-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the waiting delivery is sent once, by "shop-flows 1.3"
```

#### Scenario: A delivery whose route is gone too is skipped, saying why

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.returns-sync" on
And a delivery of the flow "shop-flows.returns-sync" on "shop-flows 1.2" is waiting to be sent
And the operator has installed "shop-flows 1.3", which no longer has the flow "shop-flows.returns-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the waiting delivery is skipped, saying its route is no longer in the code
```
