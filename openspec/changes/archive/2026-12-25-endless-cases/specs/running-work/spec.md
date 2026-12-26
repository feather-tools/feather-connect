# Running Work

## ADDED Requirements

### Requirement: A read that never fits its time limit fails
The system SHALL fail a read that passes its time limit on every try, saying that each try starts over and how to give it more time.

#### Scenario: A read that stalls part of the way every time fails

```gherkin
Given a worker hosts the packages "orders" and "invoices"
And the read of the dataset "orders" stores its first record, then stalls, every time
When the worker has tried it six times
Then the read is failed, saying it is over its time limit and how to give it more time
And a read of the dataset "invoices" on the same worker ends done
```
