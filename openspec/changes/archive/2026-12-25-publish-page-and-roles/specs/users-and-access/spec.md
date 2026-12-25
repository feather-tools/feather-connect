# Users and access

## ADDED Requirements

### Requirement: Three roles
The system SHALL give each user one of three roles, viewer, operator or administrator, and refuse to make anyone a developer, a role it no longer has, saying to give the operator role instead.

#### Scenario: A developer on a test server is an operator

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
When the operator tries to add "dev@example.com" as a developer from the command line
Then the command is refused, saying the developer role is retired and to give the operator role
And there is no user "dev@example.com"
```

### Requirement: Developers became operators
The system SHALL, when it is upgraded, make every user and token that had the developer role an operator's, and record each in the audit log.

#### Scenario: Dee is an operator after the upgrade

```gherkin
Given an install from before the developer role was retired
And its user "dee@example.com" and their token "dee-laptop" have the developer role
When the operator upgrades the database
Then "dee@example.com" and the token "dee-laptop" have the operator role
And the audit log records both changes
```

## MODIFIED Requirements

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
And the operator has made "ben@example.com" an operator from the command line
When the user makes "ben@example.com" an administrator on that page
Then the page says someone else changed "ben@example.com" since it was read, and shows an operator
```
