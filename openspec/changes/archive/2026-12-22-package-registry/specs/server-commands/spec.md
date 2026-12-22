# Server Commands

## ADDED Requirements

### Requirement: A token that may only publish
The system SHALL let an administrator make, for a user who may publish, a token that may publish package versions and do nothing else, so a CI secret that leaks can't change what runs or read any data.

#### Scenario: A publishing token is refused everything else

```gherkin
Given an administrator has made the publishing token "ci-publish" for the user "build-bot" on "staging"
When the user asks for the latest runs of "staging" with that token
Then the command fails, saying the token may only publish
```
