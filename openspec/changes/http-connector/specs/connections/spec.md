# Connections

## MODIFIED Requirements

### Requirement: The work that uses a connection gets its values
The system SHALL give the work that runs through a connection the values in force of its settings and its secrets, and only that work, with every secret masked in what the work logs. For a connection made by a connector package, a stream's work gets only the read side's values and an operation's work only the write side's. For a side that signs in with OAuth2, the work gets the current access token in place of the sign-in's secrets, which it never holds. For a side whose kind of sign-in an operator chose, the hub sends the sign-in with each call, and the package's code is never given it.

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
And the run's log never shows the access token
```

#### Scenario: The orders read never holds the shop's key

```gherkin
Given the operator has chosen an API key for the read side of "shop-api"
When a run of the flow that reads the orders ends
Then the shop's API got the key with each call
And the settings the read was given hold no key
```
