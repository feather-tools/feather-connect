# Dashboard basics

## ADDED Requirements

### Requirement: The menu shows what the person may use
The system SHALL group the menu's pages and show each signed-in person only the groups for them: Monitor for everyone; Configure for an operator or above; Approvals for an operator or above with the right to decide holds; Administration for an administrator. Hiding is display only: a page a person may not use still refuses them at its address. A viewer's menu leaves out Connectors, though a viewer may open it by its address.

#### Scenario Outline: The menu grows with the role

```gherkin
Given the user is signed in as "ann", <role>
When the user opens the dashboard
Then the menu shows the groups <groups>, and no other

Examples:
  | role                                              | groups                                        |
  | a viewer                                          | Monitor                                       |
  | an operator                                       | Monitor, Configure                            |
  | an operator with the right to decide holds        | Monitor, Approvals, Configure                 |
  | an administrator                                  | Monitor, Configure, Administration            |
  | an administrator with the right to decide holds   | Monitor, Approvals, Configure, Administration |
```

#### Scenario Outline: Each group holds its pages

```gherkin
Given the user is signed in as "ann", an administrator with the right to decide holds
When the user opens the dashboard
Then the menu's group <group> holds <pages>

Examples:
  | group          | pages                                            |
  | Monitor        | Overview, Runs, Data, Workers                    |
  | Approvals      | Holds                                            |
  | Configure      | Flows, Routes, Packages, Connections, Connectors |
  | Administration | Users, API tokens, Audit log, Registry           |
```
