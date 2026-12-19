# Dashboard basics

## ADDED Requirements

### Requirement: The menu shows what the person may use
The system SHALL show a signed-in person only the parts of the menu their role allows. Everyone
can watch work; an operator also sees setting up connections; a developer also sees building
flows; an administrator also sees managing users. A person with the approver grant, the extra right
to decide held deliveries, also sees holds.

#### Scenario Outline: The menu grows with the role

```gherkin
Given the user is signed in as "ann", <role>
When the user opens the dashboard
Then the menu shows <shown>
And the menu does not show <hidden>

Examples:
  | role                                | shown                           | hidden                           |
  | a viewer                            | runs                            | connections, flows, users, holds |
  | an operator                         | runs, connections               | flows, users, holds              |
  | a developer                         | runs, connections, flows        | users, holds                     |
  | an administrator                    | runs, connections, flows, users | holds                            |
  | an operator with the approver grant | runs, connections, holds        | flows, users                     |
```

### Requirement: Planned items show when they come
The system SHALL show a menu item that isn't built yet as not available, with when it is expected
(the release it is planned for, or "later" when none is set yet), and choosing it SHALL not take
the user anywhere.

#### Scenario: Flows show they are coming in a later release

```gherkin
Given the user is signed in as "ann", an administrator
When the user opens the dashboard
Then the menu shows flows as not available yet, planned for M1.1
And choosing flows leaves the user on the same page
```
