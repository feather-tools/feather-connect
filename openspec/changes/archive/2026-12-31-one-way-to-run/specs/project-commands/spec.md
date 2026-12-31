# Project Commands

## MODIFIED Requirements

### Requirement: Start a new flow
The system SHALL add a new flow to a project, with its code, its settings and its tests, which pass and run at once; in a folder with no project it makes the project first, named after the folder.

#### Scenario: A new flow passes its tests at once

```gherkin
Given an empty folder named "shop-flows"
When the developer starts the flow "orders-sync" in it
Then the project's tests pass
```

#### Scenario: A new flow runs at once

```gherkin
Given a hub of the developer's own is running, with a worker
And the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer tries the flow "orders-sync" on their hub
Then the answer says the run read 3 records, all 3 new, and its destination received all 3
```

### Requirement: A secret's value in the project's settings fails the check
The system SHALL fail the check when the project's settings, which are kept in git, hold a secret's value, and say to set it on the hub, without showing the value.

#### Scenario: A secret written in the project's settings is refused

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the project's settings hold the value of the secret "crm_token"
When the developer checks the project
Then the check fails, saying a secret's value never goes in the project's settings, but is set on the hub
And the answer does not show the secret's value
```

### Requirement: A program can read every answer
The system SHALL give every project command's answer, when asked, as one JSON object of a documented form that later versions keep, and end each command with an exit code that says whether it was fine, found failing problems, or was used wrongly.

#### Scenario: The program reads the finding and the exit code

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has left the key out of the flow's dataset
When a program checks the project
Then the answer lists one finding, an error of the kind "dataset-without-key" at "dataset orders-sync-records", with what is wrong and how to fix it
And the exit code says the check found failing problems
```

#### Scenario: A warning leaves the exit code fine

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the flow's dataset finds its changes by "updated_at"
When a program checks the project
Then the answer lists one finding, a warning of the kind "cursor-misses-deletes"
And the exit code says the command was fine
```

#### Scenario: A flow the project does not have is a command used wrongly

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When a program tries the flow "returns-sync" on the developer's hub
Then the answer says the project has no flow "returns-sync", and lists "orders-sync"
And the exit code says the command was used wrongly
```

## ADDED Requirements

### Requirement: The developer's token stays out of git
The system SHALL start a project so that git ignores the file holding the developer's own server addresses and tokens.

#### Scenario: Git ignores the developer's token

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows", kept in git
When the developer writes their hub's address and token into the project's ".env" file
Then git ignores the ".env" file
```

## REMOVED Requirements

### Requirement: The local settings stay out of git

**Reason**: There is no local settings file: a flow's settings and secrets are set on the hub.

**Migration**: "The developer's token stays out of git" covers the one file a developer still keeps.

### Requirement: A run shows what each destination received and what was set aside

**Reason**: A flow runs only through a hub (issue 271). `dev-loop` shows the same of a run there.

**Migration**: `fcon dev <flow>`; the scenario is `dev-loop`'s "A refused order is shown set aside".

### Requirement: A run uses the developer's local settings

**Reason**: A flow runs only through a hub, whose operator sets a flow's settings and secrets.

**Migration**: Set them on the hub's Connections page, or with `fcon connections set` and `set-secret`. A secret
with no value stops the switch: package-switch, "A secret without a value is refused".
