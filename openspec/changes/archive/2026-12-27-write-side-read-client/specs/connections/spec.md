# connections

A connector package may say its write side signs in with the read side's client unless the
operator gives it one of its own, as the SAP S4 CPI package does. Both sides then share one client
by design, so testing its connection does not warn about it.

## MODIFIED Requirements

### Requirement: The self-check warns when both sides share credentials
The system SHALL warn, when a package's connection is tested, that writes are not separated from reads if both sides use the same credentials. For sides that sign in with OAuth2, the same client id on both sides is the same credentials, except for a package whose write side signs in with the read side's client unless given its own.

#### Scenario: Both sides set with one key

```gherkin
Given both sides of "shop-till" have been set with the same key
When the operator tests the connection "shop-till"
Then the test says OK with a warning that writes are not separated from reads
```

#### Scenario: Both sides sign in with one client id

```gherkin
Given both sides of "shop-pos" have been set with the same client id, each with its own refresh token POS 1 accepts
When the operator tests the connection "shop-pos"
Then the test says OK with a warning that writes are not separated from reads
```

#### Scenario: One client by the package's choice draws no warning

```gherkin
Given the read side of "shop-erp" has been set with client details ERP 1 accepts
And the write side of "shop-erp" has been set with ERP 1's addresses only
When the operator tests the connection "shop-erp"
Then the test says OK on both sides, with no warning that writes are not separated from reads
```
