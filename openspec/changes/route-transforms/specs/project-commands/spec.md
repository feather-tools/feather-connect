# Project Commands

## ADDED Requirements

### Requirement: The check warns when a transform changed without a new version
The system SHALL warn when a dataset's transform does something different from the last built package's while its transform version, the number its author raises to have stored records made again, is the same. A change to comments or layout alone is not a change.

#### Scenario: A changed transform with the same version is named

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has built the package once
And the developer has changed what the dataset's transform does, without changing its transform version
When the developer checks the project
Then the check passes with 1 warning
And it warns that the transform changed but its transform version did not, so stored records are not made again
```

#### Scenario: A new transform version silences the warning

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has built the package once
And the developer has changed what the dataset's transform does, and raised its transform version
When the developer checks the project
Then the check passes with no warning about the transform
```
