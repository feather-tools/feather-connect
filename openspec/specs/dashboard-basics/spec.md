# Dashboard basics

## Purpose

Promises that hold on every page of the dashboard, so that other specs need not repeat them.

## Requirements

### Requirement: Pages work without scripts
The system SHALL keep its pages working, forms included, when scripts are switched off in the browser.

#### Scenario: A refused sign-in is explained with scripts off

```gherkin
Given nobody has been given access yet
And the user has switched scripts off in the browser
When the user signs in as "alex" with the password "letmein"
Then the sign-in is refused
And the user is told the user name or password is wrong, without being told which
And the page's title says the sign-in failed
```

### Requirement: Light and dark
The system SHALL show a light and a dark appearance, following the setting of the user's computer.

#### Scenario: The dashboard is dark when the computer is

```gherkin
Given the user's computer is set to the dark appearance
When the user opens the sign-in page
Then the page is shown in the dark appearance
```

### Requirement: Accessible in light and dark
The system SHALL meet the web's accessibility standard, WCAG 2.1, at its middle level, AA, in its light and its dark appearance.

#### Scenario Outline: No accessibility problem in either appearance

```gherkin
Given the user's computer is set to the <appearance> appearance
When the user opens the sign-in page, a refused sign-in and a page that does not exist
And the user opens the overview, the page to choose a password and an expired form
Then an automatic accessibility check finds no problem on any of them

Examples:
  | appearance |
  | light |
  | dark |
```

### Requirement: A missing page says so
The system SHALL answer a signed-in user who opens an address it does not have with a page that says the page was not found, and offers the way back to the overview. Someone not signed in is asked to sign in first, so the dashboard never tells a stranger which addresses exist.

#### Scenario: A missing page says it was not found

```gherkin
Given the user is signed in as "ann", an administrator
When the user opens the address of run 42, which the dashboard does not have
Then the user is told the page was not found
And the user can go on to the overview from there
```

### Requirement: Every page says where and who
The system SHALL show, on every page a signed-in user sees, the name of the environment (such as development or production) and who is signed in, with their role.

#### Scenario: The overview names the environment and the user

```gherkin
Given the product's environment is named "staging"
And the user is signed in as "ann", an administrator
When the user opens the dashboard
Then the page names the environment "staging"
And the user is shown as "ann", an administrator
```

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
