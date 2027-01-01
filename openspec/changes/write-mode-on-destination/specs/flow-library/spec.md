# flow-library

## ADDED Requirements

### Requirement: A destination says how it writes
The system SHALL take how a route writes, updating by key, replacing a whole slice or appending, from its destination alone, and refuse a destination that doesn't say, telling the developer what to add.

#### Scenario: A destination that doesn't say how it writes is refused

```gherkin
Given the developer has written the flow "orders-sync", whose own destination "crm" doesn't say how it writes
When the developer writes the catalog of "shop-flows 1.0" from that code
Then it is refused, saying the destination "crm" doesn't say how it writes
And it says to give the destination a write mode of "upsert", "replace_slice" or "append"
```
