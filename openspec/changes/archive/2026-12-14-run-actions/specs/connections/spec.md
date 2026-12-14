# Connections

## ADDED Requirements

### Requirement: Test a connection from its page
The system SHALL let an operator test a connection from its page: a worker hosting a package version that uses the connection runs the test, and the page shows "Testing…" until the outcome, then OK or the reason it failed, and when. With no live worker hosting such a package, the page says so at once and queues nothing; a second press while a test is open sends no second test.

#### Scenario: The page's test with the right key says OK

```gherkin
Given "shop-flows 1.0" has been recorded, the connection "erp-prices" needing the secret "erp-api-key"
And the operator has set the secret "erp-api-key" of "erp-prices" to the ERP's key
And a worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard
When the operator presses Test connection on the page of "erp-prices"
Then the page shows "Testing…"
And the page then shows the last test as OK, with its time
```

#### Scenario: The page's test with a wrong key says why it failed

```gherkin
Given "shop-flows 1.0" has been recorded, the connection "erp-prices" needing the secret "erp-api-key"
And the operator has set the secret "erp-api-key" of "erp-prices" to "not-the-erp-key"
And a worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard
When the operator presses Test connection on the page of "erp-prices"
Then the page then shows the last test as failed, saying the ERP refused the key, with its time
```

#### Scenario: With no worker hosting the package the page says so

```gherkin
Given "shop-flows 1.0" has been recorded
And no worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard
When the operator presses Test connection on the page of "erp-prices"
Then the page says no running worker hosts a package that uses "erp-prices"
And no test is queued
```

#### Scenario: A double click on Test connection sends one test

```gherkin
Given "shop-flows 1.0" has been recorded
And a worker hosts "shop-flows 1.0"
And an operator is signed in to the dashboard, the server slow to answer
When the operator double-clicks Test connection on the page of "erp-prices"
Then one test of "erp-prices" is queued
```
