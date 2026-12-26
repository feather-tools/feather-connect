# Package Switch

## MODIFIED Requirements

### Requirement: Only a ready version is switched on
The system SHALL refuse to switch on a version that is not installed, is withdrawn, or has a setting or secret it needs without a value, naming each check that failed.

#### Scenario: A version not installed is refused

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the switch is refused, saying "shop-flows 1.3" is not installed and to install it first
```

#### Scenario: A secret without a value is refused

```gherkin
Given the operator has installed "shop-flows 1.3", whose connection "shop-api" needs the secret "api-key", on "staging"
And the connection "shop-api" has no value for "api-key" on "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the switch is refused, naming the connection "shop-api" and its secret "api-key"
```

#### Scenario: A version that can do without its secret is switched on

```gherkin
Given the operator has installed "shop-flows 1.3", whose connection "shop-api" can do without the secret "api-key", on "staging"
And the connection "shop-api" has no value for "api-key" on "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the packages of "staging" show "shop-flows 1.3" switched on, with its checksum
```

