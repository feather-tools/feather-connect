# Flow Library

## ADDED Requirements

### Requirement: A connector can do without a secret it declares optional
The system SHALL let a connector declare a secret that may be left unset, and give the connector none when it has no value, instead of refusing its settings.

#### Scenario: The settings are read without the optional secret

```gherkin
Given the developer has written the flow "orders-sync", whose destination "crm" can do without the secret "crm_token"
When the settings of "crm" are read with no value of "crm_token" anywhere
Then the settings are in force, with no secret "crm_token"
```
