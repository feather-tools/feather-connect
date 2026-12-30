# Deliveries

## MODIFIED Requirements

### Requirement: Nothing is sent twice after a crash or a deploy
The system SHALL resume a delivery a worker left part-way, when it was killed or stopped, without sending again what the destination already took.

#### Scenario: A worker killed before the hub recorded what the warehouse took posts each order once

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse" in blocks of 2
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the worker delivering was killed after the warehouse took the first two orders, before the hub recorded them
When the user delivers to the warehouse
Then the delivery of version 1 is applied
And the warehouse holds one posting each of orders 1001, 1002 and 1003
```

#### Scenario: A delivery a killed worker left part-way goes on from where it stopped

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse" in blocks of 2
And the user has read orders 1001, 1002 and 1003 of shop 12, ordered on 18 Oct 2026
And the worker delivering was killed after the hub recorded the first two orders
When the user delivers to the warehouse
Then the delivery of version 1 is applied
And the warehouse holds one posting each of orders 1001, 1002 and 1003
And the warehouse wrote orders 1001 and 1002 only once, before the worker was killed
```
