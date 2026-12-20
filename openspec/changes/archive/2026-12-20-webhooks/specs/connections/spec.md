# Connections

## ADDED Requirements

### Requirement: A webhook's secret is one of its connection's secrets
The system SHALL list the secret a dataset's webhook is signed with among the secrets of that dataset's connection, so the operator sets it there like any other secret.

#### Scenario: The list counts the webhook's secret

```gherkin
Given "shop-flows 1.0" has been recorded, its dataset "shop-flows.orders" sent by a webhook through the connection "shop-orders"
When the operator lists the connections
Then the list shows "shop-orders", used by "shop-flows.orders", with 0 of 1 secrets set
```
