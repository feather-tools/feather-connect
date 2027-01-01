# users-and-access: three roles, and no other

## ADDED Requirements

### Requirement: Three roles and no other
The system SHALL give each user one of three roles, viewer, operator or administrator, and refuse any other, naming the three.

#### Scenario: A role that is none of the three is refused

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
When the operator tries to add "dev@example.com" as a developer from the command line
Then the command is refused, naming the three roles
And there is no user "dev@example.com"
```

## REMOVED Requirements

### Requirement: Three roles
**Reason**: It named the developer role, which no released version had (ADR 0068); "Three roles and no other" takes its place.
**Migration**: None: `--role developer` is still refused, as any unknown role is.

### Requirement: Developers became operators
**Reason**: No released version had the developer role, and no database from before it was retired can be upgraded (ADR 0068).
**Migration**: None: a database made before the starting schema is made again.
