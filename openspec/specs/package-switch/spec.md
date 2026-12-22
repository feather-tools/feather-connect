# package-switch Specification

## Purpose
In each environment a package has at most one *switched-on* version, the one whose code serves
its flows. An operator *switches* a package to another installed version, such as from
"shop-flows 1.2" to "shop-flows 1.3", without restarting anything: the switch *takes effect* once
a worker has started the new version's code, and until then the version before it keeps serving.
Runs already started finish on the code they started on. *Going back* is a switch to an older
version. Covers R2.4, R2.5, R2.18, R2.19, R2.20 and R2.21.

## Requirements

### Requirement: A switch takes effect once a worker has started the version
The system SHALL switch a package to an installed version once a worker has started that version's code, and keep the version before it serving until then.

#### Scenario: The new version serves once a worker starts it

```gherkin
Given the operator has installed "shop-flows 1.2" and "shop-flows 1.3" on "staging"
And "shop-flows 1.2" is switched on on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the packages of "staging" show "shop-flows 1.3" switched on, with its checksum
And the audit log records the switch of "shop-flows" from "1.2" to "1.3" by the operator
```

#### Scenario: The old version serves until a worker starts the new one

```gherkin
Given the operator has installed "shop-flows 1.2" and "shop-flows 1.3" on "staging"
And "shop-flows 1.2" is switched on on "staging"
And no worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the packages of "staging" show "shop-flows 1.2" switched on, switching to "1.3"
```

### Requirement: Runs finish on the version they started on
The system SHALL finish a run on the version it started on, and start the flow's new runs on the switched-on version.

#### Scenario: An unfinished run keeps its version

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And a run of the flow "shop-flows.orders-sync" on "shop-flows 1.2" has not finished
And the operator has installed "shop-flows 1.3" on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the unfinished run of "shop-flows.orders-sync" is still on "shop-flows 1.2"
And the next run of "shop-flows.orders-sync" starts on "shop-flows 1.3"
```

### Requirement: Flows keep their switch across versions
The system SHALL keep each flow on or off across a switch, start a flow new in the version off, and stop a flow the version no longer has, cancelling its work not yet started.

#### Scenario: A new flow starts off, the others keep their switch

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.orders-sync" on
And the operator has installed "shop-flows 1.3", which adds the flow "shop-flows.stock-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the catalog of "staging" lists the flow "shop-flows.orders-sync" of "shop-flows 1.3", switched on
And the catalog of "staging" lists the flow "shop-flows.stock-sync" of "shop-flows 1.3", switched off
```

#### Scenario: A flow the version no longer has stops

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.returns-sync" on
And a run of the flow "shop-flows.returns-sync" on "shop-flows 1.2" is queued
And the operator has installed "shop-flows 1.3", which no longer has the flow "shop-flows.returns-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the catalog of "staging" no longer lists the flow "shop-flows.returns-sync"
And the queued run of "shop-flows.returns-sync" is cancelled
```

### Requirement: Only a ready version is switched on
The system SHALL refuse to switch on a version that is not installed, is withdrawn, or has a setting or secret without a value, naming each check that failed.

#### Scenario: A version not installed is refused

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the switch is refused, saying "shop-flows 1.3" is not installed and to install it first
```

#### Scenario: A secret without a value is refused

```gherkin
Given the operator has installed "shop-flows 1.3", whose connection "shop-api" needs the secret "api-key", on "staging"
And the connection "shop-api" has no value for "api-key" on "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the switch is refused, naming the connection "shop-api" and its secret "api-key"
```

### Requirement: A flow is switched on only with the data it waits for
The system SHALL refuse to switch on a flow, by itself or with its package, while a flow it waits for in another package is off, and refuse a switch that leaves another package's switched-on flow waiting for a flow that is off or gone; the refusal names both flows.

#### Scenario: A flow waiting for an off flow stays off

```gherkin
Given "stock-flows 2.0" is switched on on "staging", with its flow "stock-flows.stock-feed" off
And "shop-flows 1.3" is switched on on "staging", with its flow "shop-flows.orders-sync" waiting for the data of "stock-flows.stock-feed"
When the operator switches the flow "shop-flows.orders-sync" on, on "staging"
Then the change is refused, naming "stock-flows.stock-feed", which is off
```

#### Scenario: A switch that drops a flow others wait for is refused

```gherkin
Given "stock-flows 2.0" is switched on on "staging", with its flow "stock-flows.stock-feed" on
And "shop-flows 1.3" is switched on on "staging", with its flow "shop-flows.orders-sync" on and waiting for the data of "stock-flows.stock-feed"
And the operator has installed "stock-flows 2.1", which no longer has the flow "stock-flows.stock-feed", on "staging"
When the operator switches "stock-flows" to "2.1" on "staging"
Then the switch is refused, naming "shop-flows.orders-sync" and "stock-flows.stock-feed"
```

### Requirement: Going back only to a version that has served
The system SHALL let an operator switch back to an older version only when it has served in the environment before.

#### Scenario: Going back to the version before

```gherkin
Given "shop-flows 1.2" served on "staging", and "shop-flows 1.3" is switched on now
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.2" on "staging"
Then the packages of "staging" show "shop-flows 1.2" switched on, with its checksum
```

#### Scenario: A version that never served can't be gone back to

```gherkin
Given the operator has installed "shop-flows 1.1" on "staging"
And "shop-flows 1.3" is switched on on "staging", and "shop-flows 1.1" never served there
When the operator switches "shop-flows" to "1.1" on "staging"
Then the switch is refused, saying "shop-flows 1.1" has never served on "staging"
```

### Requirement: A switch that keeps failing is shown and can be started again
The system SHALL mark a switch failed, with its last error, after its version failed to start ten times, keep the version before it on, and let an operator start the switch again or cancel it.

#### Scenario: A failed switch is shown and started again

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And the switch of "shop-flows" to "1.3" on "staging" failed to start ten times, the last time with "no free host slot"
When the operator lists the packages of "staging"
Then the packages of "staging" show "shop-flows 1.2" switched on, the switch to "1.3" failed with "no free host slot"
When the operator starts the switch of "shop-flows" on "staging" again
Then the packages of "staging" show "shop-flows 1.2" switched on, switching to "1.3"
```

### Requirement: Work of a version no longer installed runs only when asked
The system SHALL refuse to retry a task whose package version is no longer installed, naming the version, unless the operator chooses to run it on the switched-on version.

#### Scenario: A retry on the switched-on version

```gherkin
Given a deliver task of "shop-flows 1.2" failed on "staging"
And "shop-flows 1.3" is switched on on "staging", and "shop-flows 1.2" was uninstalled
When the operator retries the task on "staging"
Then the retry is refused, saying "shop-flows 1.2" is no longer installed
When the operator retries the task on "staging" on the switched-on version
Then the task is queued again on "shop-flows 1.3"
```

### Requirement: Switching needs an operator
The system SHALL let an operator or anyone above switch, cancel and restart a switch, asking for a reason where the environment needs one.

#### Scenario: Switching in "production" needs a reason

```gherkin
Given the operator has installed "shop-flows 1.3" on the protected environment "production"
When the operator switches "shop-flows" to "1.3" on "production", giving no reason
Then the switch is refused, saying "production" needs a reason for every change
```

### Requirement: Each package's state is shown
The system SHALL show anyone signed in each package's switched-on version and checksum, a switch in progress or failed, and a switched-on version that was withdrawn.

#### Scenario: A withdrawn version that is switched on is flagged

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
When the operator withdraws "shop-flows 1.2" on "staging"
Then the packages of "staging" show "shop-flows 1.2" switched on, running a withdrawn version
```
