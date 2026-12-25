# Server Commands

## MODIFIED Requirements

### Requirement: An administrator gives out tokens
The system SHALL let an administrator make a token for one of the environment's users, with a role and, when asked, the right to see personal data.

#### Scenario: The new token shows the environment's name

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
When the user asks for the status of "staging" with that token
Then the answer names the environment "staging"
```

### Requirement: A token never acts above its user
The system SHALL let a token do only what both its own role and its user's role allow, at each request, and refuse it while its user is disabled.

#### Scenario: A token whose user became a viewer cannot retry

```gherkin
Given the flow "shop-flows.orders-sync" on "staging" whose delivery to "crm" failed
And an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
And the administrator has made "build-bot" a viewer
When the user retries the failed delivery with that token
Then the command fails, saying retrying needs an operator
```

#### Scenario: A disabled user's token is refused

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
And the administrator has disabled "build-bot"
When the user asks for the status of "staging" with that token
Then the command fails, saying the token is not valid for "staging"
```

### Requirement: An administrator revokes a token
The system SHALL let an administrator revoke a token, which stops working at once, and record that in the audit log.

#### Scenario: A revoked token is refused

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
And the administrator has revoked the token "ci"
When the user asks for the status of "staging" with that token
Then the command fails, saying the token is not valid for "staging"
And it says to ask an administrator for a new token
And the audit log records the revocation of "ci"
```

### Requirement: An expired token is refused
The system SHALL refuse a token after its expiry, the same way as an unknown or revoked one.

#### Scenario: The token's last day has passed

```gherkin
Given an administrator made the token "ci" for the user "build-bot" with the operator role on "staging" to last 1 day, 2 days ago
When the user asks for the status of "staging" with that token
Then the command fails, saying the token is not valid for "staging"
```

### Requirement: A program reads every server command's answer
The system SHALL give every server command's answer in the project commands' readable form and exit codes.

#### Scenario: A program reads the environment's name

```gherkin
Given an administrator has made the token "ci" for the user "build-bot" with the operator role on "staging"
When a program asks for the status of "staging" with that token
Then the answer names the environment "staging"
And the exit code says the command was fine
```
