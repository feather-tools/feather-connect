# Package Registry

## ADDED Requirements

### Requirement: The registry's indexes and limits on a page
The system SHALL let an administrator list, add and remove the package indexes, and set how much space packages may take and how often a token may publish.

#### Scenario: The team's own index added, then removed

```gherkin
Given the user is signed in as "ann", an administrator
When the user adds the team's own package index on the registry page, with a password
Then the registry page lists the index
When the user removes the index, after being told that libraries then come from the public index
Then the registry page no longer lists the index
```

#### Scenario: An address that holds a password is refused

```gherkin
Given the user is signed in as "ann", an administrator
When the user adds a package index whose address holds a password
Then the user is told to give the password in its own field
And the password is nowhere on the page
```

#### Scenario: Publishing more often allowed

```gherkin
Given the user is signed in as "ann", an administrator
When the user sets the registry to 30 publishes an hour
Then the registry page shows 30 publishes an hour
```
