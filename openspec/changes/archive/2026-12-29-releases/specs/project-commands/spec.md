# Project Commands

## ADDED Requirements

### Requirement: A new project finds the product's packages
A new project SHALL get each of the product's packages from the product's package index (the address that lists every release's packages) and never from anywhere else, with nothing for the developer to set up.

#### Scenario: The first lock of a new project

```gherkin
Given version "0.1.0" of the product is released
When the developer starts the flow "orders-sync" in an empty folder named "shop-flows"
And locks the project's libraries, fixing the exact version of each
Then the flow library and the command line come from the product's package index, at version "0.1.0"
And the public package index was asked for none of the product's packages
```

#### Scenario: A connector added later

```gherkin
Given version "0.1.0" of the product is released
And the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer adds the Postgres connector to the project
Then it comes from the product's package index, at version "0.1.0"
```
