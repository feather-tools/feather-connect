# project-commands

## MODIFIED Requirements

### Requirement: A program can read every answer
The system SHALL give every command's answer, when asked, as one JSON object of a documented form that later versions keep, a command that fails saying in it what is wrong and what to do, and end each command with an exit code that says whether it was fine, found failing problems, or was used wrongly.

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
And the answer's error says what is wrong and what to do
And the exit code says the command was used wrongly
```

## REMOVED Requirements

### Requirement: The check warns when a transform changed without a new version
**Reason**: A dataset's transform version made nothing happen on the hub: stored records are never made again from it (the owner, 29-Dec-2026, #209 candidate 4).
**Migration**: Remove `transform_version=` from the dataset's declaration.
