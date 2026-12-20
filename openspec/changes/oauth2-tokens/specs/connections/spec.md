# Connections

## MODIFIED Requirements

### Requirement: The work that uses a connection gets its values
The system SHALL give the work that runs through a connection the values in force of its settings and its secrets, and only that work, with every secret masked in what the work logs. For a connection made by a connector package, a stream's work gets only the read side's values and an operation's work only the write side's. For a side that signs in with OAuth2, the work gets the current access token in place of the sign-in's secrets, which it never holds.

#### Scenario: A read uses the operator's base address and the API key, masked in its log

```gherkin
Given the operator has set the base address of "erp-prices" to "https://erp-test.example.test/api" and its secret "erp-api-key" to "k3y-0f-the-trial"
When a run of the flow that reads "shop-flows.prices" ends
Then the read used the base address "https://erp-test.example.test/api" and the key "k3y-0f-the-trial"
And the run's log shows the key only masked
```

#### Scenario: The invoices read never holds the write side's key

```gherkin
Given the operator has set the read side's "api-key" of "shop-till" to "r34d-k3y" and the write side's to "wr1te-k3y"
When a run of the flow that reads "shop-flows.invoices" ends
Then the read used the key "r34d-k3y"
And the read was never given "wr1te-k3y"
```

#### Scenario: The invoices read never holds the refresh token

```gherkin
Given the operator has set the read side of "shop-pos" with the client details and refresh token POS 1 accepts
When a run of the flow that reads the invoices of "shop-pos" ends
Then the read held an access token from POS 1
And the read was never given the client secret or the refresh token
And the run's log shows the access token only masked
```

### Requirement: The self-check warns when both sides share credentials
The system SHALL warn, when a package's connection is tested, that writes are not separated from reads if both sides use the same credentials. For sides that sign in with OAuth2, the same client id on both sides is the same credentials.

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
