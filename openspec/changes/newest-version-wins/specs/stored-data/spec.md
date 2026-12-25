# Stored Data

## ADDED Requirements

### Requirement: A read overtaken by another is refused
The system SHALL refuse a developer's changes-only read when another read of the same dataset was kept since it began, and say to read again.

#### Scenario: The orders were read again meanwhile

```gherkin
Given a dataset of orders, split by shop and by day
And the user has started reading the changes of the orders, and the read has not ended
And another read of the orders was kept since
When the user's read ends
Then the read is refused, and the user is told to read the orders again
And nothing of it is kept
```
