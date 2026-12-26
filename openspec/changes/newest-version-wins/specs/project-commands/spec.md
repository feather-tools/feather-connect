# Project Commands

## ADDED Requirements

### Requirement: The check warns of a full read that can't delete
The system SHALL warn, without failing the check, of a dataset polled in full, not pushed, whose source can't fetch one record by its key, and say what to add. A pushed dataset compared on a schedule without such a fetch fails the check instead.

#### Scenario: The orders' source can only be read in full

```gherkin
Given a project whose orders are polled in full from a source that can't fetch an order by its key
When the developer checks the project
Then the check passes with a warning that orders deleted at the source are kept, and to add a fetch by key to the source
```
