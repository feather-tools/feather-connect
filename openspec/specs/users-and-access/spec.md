# Users and access

## Purpose

Who may use the dashboard, and how they stay signed in safely. People sign in with a user name and
a password; each user belongs to one tenant and has one role: viewer, operator or administrator. An administrator looks after users, API tokens and the audit log on the dashboard's
Administration pages, or with `fcon users` and `fcon tokens` on the server's machine (ADR 0050):
adding, a new role, disabling, a lost password reset, and the rights to decide holds and to see
personal data.

## Requirements

### Requirement: Sign in first
The system SHALL show the sign-in page to someone who opens the dashboard's front page without being signed in.

#### Scenario: The dashboard opens on the sign-in page

```gherkin
Given the user is not signed in
When the user opens the dashboard
Then the sign-in page names the product
And it asks for the user's name and password, with a button to sign in
```

### Requirement: A refused sign-in gives no hint
The system SHALL refuse a sign-in with a wrong user name or password without saying which of the two was wrong.

#### Scenario: The refusal does not say which part was wrong

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And the user is not signed in
When the user signs in as "ann" with the password "letmein"
Then the sign-in is refused
And the user is told the user name or password is wrong, without being told which
And the page's title says the sign-in failed
```

#### Scenario: A name nobody has is refused in the same words

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And the user is not signed in
When the user signs in as "alex" with the password "blue-harbour-lamp"
Then the sign-in is refused
And the user is told the user name or password is wrong, without being told which
```

### Requirement: The first administrator from the command line
The system SHALL let whoever installs it make its first user from the command line, and SHALL make the first user an administrator, so there is never a user but no administrator.

#### Scenario: The first user is an administrator

```gherkin
Given a new install with no users
When the operator adds the user "ann" from the command line, with the password "blue-harbour-lamp"
And the user signs in as "ann" with the password "blue-harbour-lamp"
Then the user sees the overview
And the user is shown as "ann", an administrator
```

### Requirement: The first administrator from a setting
The system SHALL, on a host where commands are awkward, make the first administrator named in its settings when it starts with no users, with a one-time password that only its log shows, once.

#### Scenario: The log gives a one-time password once

```gherkin
Given a new install with no users
And the product's settings name "ann" as the first administrator
When the operator starts the product
Then its log gives a one-time password for "ann", and says to sign in and choose a new one
And after a restart its log gives no password again
```

### Requirement: Sign in
The system SHALL let a user who gives their user name and password sign in, and keep them signed in from page to page.

#### Scenario: Signed in, the user sees the overview

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And the user is not signed in
When the user signs in as "ann" with the password "blue-harbour-lamp"
Then the user sees the overview
And the user is still signed in when they open the dashboard again
```

### Requirement: Back to the page asked for
The system SHALL, after a sign-in, take the user back to the dashboard page they had asked for, and to the overview when the page asked for is on another site.

#### Scenario: Back at the page asked for

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And the user is not signed in
When the user opens the address of run 42
And signs in as "ann" with the password "blue-harbour-lamp"
Then the user is at the address of run 42
```

#### Scenario: A link to another site leads to the overview

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And the user is not signed in
When the user follows a sign-in link that would send them on to another site
And signs in as "ann" with the password "blue-harbour-lamp"
Then the user sees the overview
```

### Requirement: A given password works once
The system SHALL accept a password the user was given, by the operator or in the log, for one sign-in, and ask the user to choose their own before any other page opens. The first user's password, typed by whoever installs the product, is their own and works on.

#### Scenario: A new user chooses their own password

```gherkin
Given "ben@example.com" was added as an operator with the first password "given-once-0001"
When the user signs in as "ben@example.com" with the password "given-once-0001"
Then the user is asked to choose their own password before going on
And the user sees the overview once they have chosen "ben-own-password-1"
```

#### Scenario: Every page leads to choosing a password first

```gherkin
Given "ben@example.com" was added as an operator with the first password "given-once-0001"
And the user has signed in as "ben@example.com" with the password "given-once-0001"
When the user opens the dashboard without choosing a password
Then the user is asked to choose their own password before going on
```

#### Scenario: The given password works only once

```gherkin
Given "ben@example.com" was added as an operator with the first password "given-once-0001"
And the user has signed in as "ben@example.com" and chosen the password "ben-own-password-1"
When the user signs out, and signs in as "ben@example.com" with the password "given-once-0001"
Then the sign-in is refused
```

### Requirement: Passwords hard to guess
The system SHALL refuse a password that is short, very common or the user's own name, and say which rule it broke; it SHALL ask for no particular mix of characters.

#### Scenario Outline: A weak password is refused, saying why

```gherkin
Given "ben@example.com" was added as an operator with the first password "given-once-0001"
And the user has signed in as "ben@example.com" with the password "given-once-0001"
When the user chooses the password "<password>"
Then the password is refused, because it is <reason>
And the user is still asked to choose their own password

Examples:
  | password       | reason             |
  | short-one      | too short          |
  | password123456 | too common         |
  | ben@example.com | the user's own name |
```

### Requirement: Signing out ends every session
The system SHALL end every session of a user (each browser they are signed in on) when they sign out, choose a new password, or are disabled.

#### Scenario: Signing out on one computer signs out the other

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And the user is signed in as "ann" on two computers
When the user signs out on one of them
Then the user is no longer signed in on the other
```

#### Scenario: A new password signs out the other computer

```gherkin
Given "ben@example.com" was added as an operator with the first password "given-once-0001"
And the user has signed in as "ben@example.com" with the password "given-once-0001" on two computers
When the user chooses the password "ben-own-password-1" on one of them
Then the user is no longer signed in on the other
```

#### Scenario: A disabled user is signed out at once

```gherkin
Given "ben@example.com" is an operator with the password "ben-own-password-1"
And the user is signed in as "ben@example.com"
When the operator disables "ben@example.com" from the command line
Then the user is no longer signed in
And signing in as "ben@example.com" with the password "ben-own-password-1" is refused
```

### Requirement: Sessions run out
The system SHALL end a session left unused for 12 hours, and any session 7 days after its sign-in.

#### Scenario: A session left for a night has ended

```gherkin
Given the user is signed in as "ann"
When the user comes back after 13 hours without using the dashboard
Then the user is asked to sign in again
```

### Requirement: Guessing is slowed
The system SHALL, after 3 failed sign-ins in 15 minutes for one user name or from one address, make each further attempt wait longer, up to a minute, and SHALL never lock anyone out.

#### Scenario: Even the right password waits after repeated failures

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And someone has failed to sign in as "ann" 3 times in a row
When the user signs in as "ann" with the password "blue-harbour-lamp" at once
Then the sign-in is refused, in the same words as a wrong password
And signing in as "ann" with the password "blue-harbour-lamp" works once the wait has passed
```

#### Scenario: Guessing other names from one address is slowed too

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
And someone at the user's address has failed to sign in as 3 different names
When the user signs in as "ann" with the password "blue-harbour-lamp" at once
Then the sign-in is refused, in the same words as a wrong password
```

### Requirement: Forged forms are refused
The system SHALL refuse a form that was not sent from a page it showed in the same session, tell the user the form has expired, and do nothing it asked.

#### Scenario: An old page's form is refused as expired

```gherkin
Given the user is signed in as "ann", with the overview open
And the user has since signed out and back in from another tab
When the user signs out from the overview opened before
Then the user is told the form has expired, and to reload the page
And the user can go on to the overview from there
And the user is still signed in
```

#### Scenario: A form sent from another site is refused

```gherkin
Given the user is signed in as "ann"
When a page on another site sends the dashboard a sign-out form
Then the form is refused as expired
And the user is still signed in
```

### Requirement: Look after users from the command line
The system SHALL let the operator add, list, disable and enable users and change their role from the command line; a change of role holds from the user's next page.

#### Scenario: A new role shows at once

```gherkin
Given "ben@example.com" is an operator with the password "ben-own-password-1"
And the user is signed in as "ben@example.com"
When the operator makes "ben@example.com" a viewer from the command line
And the user opens the dashboard again
Then the user is shown as "ben@example.com", a viewer
```

#### Scenario: A user enabled again gets in

```gherkin
Given "ben@example.com" is an operator with the password "ben-own-password-1"
And the operator has disabled "ben@example.com" from the command line
When the operator enables "ben@example.com" from the command line
And the user signs in as "ben@example.com" with the password "ben-own-password-1"
Then the user sees the overview
```

### Requirement: Always an administrator
The system SHALL refuse to disable or demote the last active administrator, and say why.

#### Scenario: The only administrator keeps the role

```gherkin
Given "ann" is the only administrator
When the operator makes "ann" an operator from the command line
Then the change is refused, because "ann" is the only administrator
And "ann" is still an administrator
```

#### Scenario: The only administrator cannot be disabled

```gherkin
Given "ann" is the only administrator
When the operator disables "ann" from the command line
Then the change is refused, because "ann" is the only administrator
```

### Requirement: Every sign-in is recorded
The system SHALL record in the audit log (a record of who did what, which nobody can change) every sign-in, refused sign-in, sign-out, password change and change to a user, with the visitor's address, and SHALL never record a password.

#### Scenario: A refused and a good sign-in are both recorded

```gherkin
Given "ann" is an administrator with the password "blue-harbour-lamp"
When the user signs in as "ann" with the password "letmein"
And signs in as "ann" with the password "blue-harbour-lamp"
Then the audit log records a refused and a successful sign-in for "ann", from the user's address
And no password appears anywhere in the audit log
```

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
And the operator has made "ben@example.com" an operator from the command line
When the user makes "ben@example.com" an administrator on that page
Then the page says someone else changed "ben@example.com" since it was read, and shows an operator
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
