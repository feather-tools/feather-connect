# Package Install

## ADDED Requirements

### Requirement: An operator installs a version from the package's page
The system SHALL let an operator install a published version from its package's page, and keep that page up to date by itself until the version is installed, or refused with what to do; an install that waits for a worker says so, and how to start one, and the page then stops refreshing itself. A page's own refresh is not use: a page left open is still signed out for idleness.

#### Scenario: The page shows the version installed

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And a worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
When the operator installs "1.3" from the page of the package "shop-flows"
Then the page then shows "shop-flows 1.3" as installed, without the operator doing anything more
And the audit log records the install of "shop-flows 1.3" by the operator
```

#### Scenario: The page says an install waits for a worker

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And no worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
When the operator installs "1.3" from the page of the package "shop-flows"
Then the page shows "shop-flows 1.3" as installing, waiting for a worker
```

#### Scenario: A refused version says what to do

```gherkin
Given the developer has published "shop-flows 1.3", whose code fails when it is imported, to "staging"
And a worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
When the operator installs "1.3" from the page of the package "shop-flows"
Then the page then shows "shop-flows 1.3" as refused, with the code's error and what to do
```

#### Scenario: A double click installs once

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And no worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
When the operator double-clicks to install "1.3" on the page of the package "shop-flows"
Then one install of "shop-flows 1.3" is queued
```
