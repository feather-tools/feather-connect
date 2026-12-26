# package-install Specification

## Purpose
A published package version, such as "shop-flows 1.3", is kept in an environment's registry but
does nothing until it is *installed*. Installing gets it ready to run: a worker sets up the
version's own copy of its code and libraries, taken only from the registry and checked against
their fingerprints, then *loads* it, importing its code in a process of its own, cut off from the
server, to find what it declares. The server records the version's flows, datasets and routes in
the catalog; a new flow starts *switched off*, so nothing runs until someone switches it on.
A version whose code does not load is *refused* and can't be used. A bad version can be
*withdrawn*, so it is never picked by mistake, and a version no longer wanted can be
*uninstalled*, keeping its history. A *trial version* is one numbered as a test before a release,
such as "1.4rc1". Covers R2.3, R2.6, R2.12 (in part), R2.13, R2.15 and R2.16 (in part).

## Requirements

### Requirement: An installed version is ready, its flows switched off
The system SHALL install a published version by loading it on a worker and recording what it declares in the catalog, every new flow switched off.

#### Scenario: A version is installed with its flow off

```gherkin
Given the developer has published "shop-flows 1.3", which declares the flow "orders-sync", to "staging"
And a worker is running for "staging"
When the operator installs "shop-flows 1.3" on "staging"
Then the answer says "shop-flows 1.3" is installed
And the catalog of "staging" lists the flow "shop-flows.orders-sync", switched off
```

#### Scenario: Installing it again says so

```gherkin
Given the operator has installed "shop-flows 1.3" on "staging"
When the operator installs "shop-flows 1.3" on "staging"
Then the answer says "shop-flows 1.3" is already installed
```

### Requirement: An install waits for a worker
The system SHALL queue an install when no worker is running, say that it waits for a worker, and finish it once a worker starts.

#### Scenario: No worker is running

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And no worker is running for "staging"
When the operator installs "shop-flows 1.3" on "staging"
Then the answer says "shop-flows 1.3" is waiting for a worker
```

### Requirement: Without a version, the newest one is installed
The system SHALL install, when no version is named, the newest published version that is not withdrawn and not a trial version, show its version, checksum and publisher, and record them in the audit log.

#### Scenario: The newest version not withdrawn is chosen

```gherkin
Given the developer has published "shop-flows 1.3" and "shop-flows 1.4" to "staging"
And the operator has withdrawn "shop-flows 1.4" on "staging"
And a worker is running for "staging"
When the operator installs "shop-flows" on "staging" without naming a version
Then the answer says it chose "shop-flows 1.3", with its checksum and who published it
And the audit log records the install of "shop-flows 1.3" with its checksum
```

#### Scenario: A trial version only when named

```gherkin
Given the developer has published "shop-flows 1.3" and "shop-flows 1.4rc1" to "staging"
And a worker is running for "staging"
When the operator installs "shop-flows" on "staging" without naming a version
Then the answer says it chose "shop-flows 1.3"
```

### Requirement: A version that does not load is refused
The system SHALL refuse a version whose code can't be imported, or whose host keeps crashing, naming the load check, what is wrong and the fix; a refused version can't be used.

#### Scenario: Code that fails to import is refused

```gherkin
Given the developer has published "shop-flows 1.3", whose code fails when it is imported, to "staging"
And a worker is running for "staging"
When the operator installs "shop-flows 1.3" on "staging"
Then the install is refused by the load check, saying what the code's error was
And the catalog of "staging" does not list "shop-flows 1.3"
```

#### Scenario: A load that crashes its process three times is refused

```gherkin
Given the developer has published "shop-flows 1.3", whose code ends its own process when it is imported, to "staging"
And a worker is running for "staging"
When the operator installs "shop-flows 1.3" on "staging"
Then the install is refused by the load check, saying its process crashed three times
```

### Requirement: A withdrawn version is never installed
The system SHALL let an operator withdraw a version, so that no install picks it or installs it, and keep its entry in the registry.

#### Scenario: A withdrawn version can't be installed

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And the operator has withdrawn "shop-flows 1.3" on "staging"
When the operator installs "shop-flows 1.3" on "staging"
Then the install is refused, saying "shop-flows 1.3" is withdrawn and to publish a new version
```

#### Scenario: Withdrawing in "production" needs a reason

```gherkin
Given the developer has published "shop-flows 1.3" to the protected environment "production"
When the operator withdraws "shop-flows 1.3" on "production", giving no reason
Then the withdrawal is refused, saying "production" needs a reason for every change
```

### Requirement: Uninstalling keeps the history
The system SHALL uninstall a version only when no unfinished work uses it, keeping its catalog, runs and data, and let it be installed again.

#### Scenario: An uninstalled version can be installed again

```gherkin
Given the operator has installed "shop-flows 1.3" on "staging"
When the operator uninstalls "shop-flows 1.3" on "staging"
Then the answer says "shop-flows 1.3" is uninstalled
And the catalog of "staging" still lists the flow "shop-flows.orders-sync"
And the operator can install "shop-flows 1.3" on "staging" again
```

#### Scenario: A version with unfinished work stays installed

```gherkin
Given the operator has installed "shop-flows 1.3" on "staging"
And a run of the flow "shop-flows.orders-sync" on "shop-flows 1.3" has not finished
When the operator uninstalls "shop-flows 1.3" on "staging"
Then the command fails, saying unfinished work uses "shop-flows 1.3" and to wait for it or cancel it
```

### Requirement: Installing needs an operator
The system SHALL let an operator or anyone above install, withdraw and uninstall, and refuse anyone else, saying it needs an operator.

#### Scenario: A publishing token publishes, then is told who installs

```gherkin
Given the developer has the publishing token "ci-publish" for "staging"
When the developer publishes "shop-flows 1.3" to "staging" and asks to install it, with that token
Then "staging" keeps "shop-flows 1.3"
And the answer says installing it needs an operator
```

#### Scenario: An operator publishes and installs in one step

```gherkin
Given a worker is running for "staging"
When the operator publishes "shop-flows 1.3" to "staging" and asks to install it
Then the answer says "shop-flows 1.3" is published and installed
```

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
