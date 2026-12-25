# Users and Access

## ADDED Requirements

### Requirement: The Administration pages are an administrator's
The system SHALL show the users, the API tokens, the audit log and the registry only to an administrator.

#### Scenario: An operator is refused the users

```gherkin
Given the user is signed in as "olive", an operator
When the user opens the users page
Then the user is refused the page
```

### Requirement: Look after users on the pages
The system SHALL let an administrator add a user with a password that works once, change a user's role, and disable or enable them; and refuse a change made since the page was read.

#### Scenario: A user added on the page chooses their own password

```gherkin
Given the user is signed in as "ann", an administrator
When the user adds "ben@example.com" as an operator on the users page, with the first password "ben-first-password-1"
Then the users page lists "ben@example.com", an operator
And signing in as "ben@example.com" with that password asks for a password of their own
```

#### Scenario: Two administrators change Ben's role

```gherkin
Given the user is signed in as "ann", an administrator
And "ben@example.com" was added as a viewer with the first password "ben-first-password-1"
And the user has the page of "ben@example.com" open
And the operator has made "ben@example.com" a developer from the command line
When the user makes "ben@example.com" an operator on that page
Then the page says someone else changed "ben@example.com" since it was read, and shows a developer
```

### Requirement: A lost password is reset by an administrator
The system SHALL let an administrator give a person who lost their password a new one, on the person's page or with `fcon users reset-password` on the server's machine. The new password works for one sign-in, after which the person chooses their own; every session of theirs ends at once, their API tokens keep working, and the audit log records the reset without the password (the owner, 25-Dec-2026).

#### Scenario: Ben's lost password reset on his page

```gherkin
Given "ben@example.com" is an operator with the password "ben-own-password-1"
And "ben@example.com" is signed in on another computer
And the user is signed in as "ann", an administrator
When the user resets the password of "ben@example.com" to "ben-reset-password-1" on their page
Then "ben@example.com" is signed out on the other computer, and the password "ben-own-password-1" is refused
And signing in as "ben@example.com" with that password asks for a password of their own
And no password appears anywhere in the audit log
```

### Requirement: API tokens made and revoked on a page
The system SHALL let an administrator make an API token, shown once, and revoke one, and list each with its owner, role, scope, last use and expiry.

#### Scenario: A token made, then revoked

```gherkin
Given the user is signed in as "ann", an administrator
When the user makes the token "ci-publish" on the tokens page
Then the token is shown, never used
When the token is used
Then the tokens page shows when it was last used
And it is not shown when the user opens the tokens page again
When the user revokes the token "ci-publish"
Then the tokens page lists "ci-publish" as revoked, and it no longer works
```

### Requirement: Who did what, on a page
The system SHALL list who did what to which item and when, newest first, narrowed by person, action and item at an address that can be shared.

#### Scenario: Ben's new role in the audit log

```gherkin
Given the user is signed in as "ann", an administrator
And "ben@example.com" was added as a viewer with the first password "ben-first-password-1"
And the user has made "ben@example.com" an operator on their page
When the user narrows the audit log to what "ann" did to "ben@example.com"
Then it lists "ann" changing the role of "ben@example.com" from viewer to operator
And opening the same address again lists the same
```

### Requirement: The right to see personal data
The system SHALL let an administrator give a person the right to see personal data, and take it back.

#### Scenario: Ben is given the right

```gherkin
Given the user is signed in as "ann", an administrator
And "ben@example.com" was added as an operator with the first password "ben-first-password-1"
When the user gives "ben@example.com" the right to see personal data on their page
Then the page of "ben@example.com" shows they may see personal data
```
