# approvals: a rule is written with symbols alone

## ADDED Requirements

### Requirement: A rule is written with symbols alone
The system SHALL write a rule with symbols, such as "price change > 30%" for a price that moves more than 30% or "price < 1.00" for a price below 1.00, on the pages, at the command line and in a flow, and refuse a rule written any other way, saying what a rule is.

#### Scenario: A rule written in words is refused

```gherkin
Given a dataset of prices, split by store, delivered to the route "tills"
When the operator tries to set the rule "price moves over 30%" on "tills" at the command line
Then the command is refused, saying a rule is written like "price change > 30%"
```

## REMOVED Requirements

### Requirement: A rule is written one way, with symbols
**Reason**: It kept the earlier words, which only versions never released wrote (ADR 0068); "A rule is written with symbols alone" takes its place.
**Migration**: Write the rule with symbols: `price moves over 30%` is `price change > 30%`.
