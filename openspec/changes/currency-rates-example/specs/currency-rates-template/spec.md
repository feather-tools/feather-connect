# Currency Rates Template

## Purpose
The *currency rates* template is a complete flow a developer copies into a project of their own and
then changes freely. It runs on live data: it reads daily currency rates from Frankfurter, a free
public web API that needs no key, and keeps each rate in a Postgres database. The flow runs every 6
hours; that is the code's default, and an operator can change it. The copy comes with the statements
that make the database's table, made-up rates for its tests, and a step-by-step guide. In the examples
a stand-in gives made-up rates, so they never depend on the real API. They use what 1 US dollar is
worth in Indian rupees. Covers R1.7 and R13.11 for this template.

## ADDED Requirements

### Requirement: Each day's rates are kept
The system SHALL keep each day's rate of each currency in the database, from a project started from the template.

#### Scenario: The rupee's rates reach the database

```gherkin
Given the developer has started a project from the template "currency-rates" in an empty folder named "my-rates"
And the project is pointed at a rates service and at a database whose table it has made
And the rates service gives the dollar at 85.40 rupees for 2026-12-29 and at 85.52 for 2026-12-30
When the developer runs the flow "rates-to-postgres"
Then the database holds the dollar at 85.40 rupees for 2026-12-29 and at 85.52 for 2026-12-30
```

### Requirement: Later runs bring only what moved
A later run SHALL add a new day's rate and correct one that changed within the last week, and write nothing else.

#### Scenario: A new day, and the day before corrected

```gherkin
Given the developer has run the flow "rates-to-postgres", and the database holds the dollar at 85.40 rupees for 2026-12-29 and at 85.52 for 2026-12-30
And the rates service has since corrected 2026-12-29 to 85.45 rupees, and gives 85.60 for 2026-12-31
When the developer runs the flow "rates-to-postgres" again
Then the database holds the dollar at 85.45 rupees for 2026-12-29 and at 85.60 for 2026-12-31
And that run asked only for the rates since 2026-12-23
And that run wrote 2 rates
```
