# server-commands

## MODIFIED Requirements

### Requirement: A setting with no value anywhere is found
The system SHALL check a project against an environment as well as offline, reporting each setting with no value in the code or the environment.

#### Scenario: A value set on the environment passes

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And its connector needs the setting "region", with no value in the code
And an earlier version of "shop-flows" is on "staging", where an operator has set "region" to "eu"
When the developer checks the project against "staging"
Then the check passes with no finding
```

#### Scenario: A value set nowhere fails

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And its connector needs the setting "region", with no value in the code
When the developer checks the project against "staging"
Then the check fails, saying "region" has no value on "staging"
```

## ADDED Requirements

### Requirement: An approver lists the holds a page at a time
The system SHALL list an environment's holds from the command line a page at a time, those that wait first, oldest on top, and say where the next page starts.

#### Scenario: Thirty holds on two pages

```gherkin
Given 30 holds wait on "staging"
And an administrator has made the token "lead" for the approver "dana" with the operator role and the right to decide holds on "staging"
When a program lists the holds of "staging" with that token, then the next page
Then the first answer gives the 25 oldest holds and where the next page starts
And the second answer gives the other 5, and no next page
```
