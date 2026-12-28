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
The system SHALL keep each flow on or off across a switch, start a flow new in the version off, and stop a flow the version no longer has, cancelling its runs not yet started.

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
The system SHALL refuse to switch on a version that is not installed, is withdrawn, or has a setting or secret it needs without a value, naming each check that failed.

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

#### Scenario: A version that can do without its secret is switched on

```gherkin
Given the operator has installed "shop-flows 1.3", whose connection "shop-api" can do without the secret "api-key", on "staging"
And the connection "shop-api" has no value for "api-key" on "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the packages of "staging" show "shop-flows 1.3" switched on, with its checksum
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

### Requirement: The Packages pages are an operator's
The system SHALL show the Packages pages only to an operator or anyone above, and refuse a viewer who opens or posts to one. A viewer still sees each package's state with the command line.

#### Scenario: A viewer is refused the Packages page

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And a viewer is signed in to the dashboard of "staging"
When the viewer opens the Packages page
Then the viewer is refused the page
And a switch of "shop-flows" the viewer sends is refused
```

### Requirement: The Packages page shows each package's state
The system SHALL list, on the Packages page, every package with its switched-on version, if it has one, and its state, in the same words as the command line.

#### Scenario: A package only published has no version switched on

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And an operator is signed in to the dashboard of "staging"
When the operator opens the Packages page
Then it lists "shop-flows" with none switched on
```

#### Scenario: A failed switch shows its last error

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And the switch of "shop-flows" to "1.3" on "staging" failed to start ten times, the last time with "no free host slot"
And an operator is signed in to the dashboard of "staging"
When the operator opens the Packages page
Then it lists "shop-flows" with "1.2" switched on, "failed to switch to 1.3", with "no free host slot"
And the state of "shop-flows" reads the same in the command line's list
```

#### Scenario: A withdrawn version that is switched on shows on the page

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And the operator has withdrawn "shop-flows 1.2" on "staging"
And an operator is signed in to the dashboard of "staging"
When the operator opens the Packages page
Then it lists "shop-flows" with "1.2" switched on, "running a withdrawn version"
```

### Requirement: A package's page lists its versions
The system SHALL list, on a package's page, its versions, newest first, each with its state, such as published or installed, and which one is switched on.

#### Scenario: One version is switched on and a newer one is only published

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And the developer has published "shop-flows 1.3" to "staging"
And an operator is signed in to the dashboard of "staging"
When the operator opens the page of the package "shop-flows"
Then it shows "1.3" as published, then "1.2" as installed and switched on
```

### Requirement: A switch from the page is confirmed first
The system SHALL ask an operator who switches a package from its page to confirm, naming the version and the flows it adds, drops and keeps, and to give a reason where the environment needs one, and switch only then.

#### Scenario: The confirmation names the flow added and the flow dropped

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.returns-sync" on
And "shop-flows 1.2" also has the flow "shop-flows.orders-sync"
And the operator has installed "shop-flows 1.3", which adds the flow "shop-flows.stock-sync" and no longer has the flow "shop-flows.returns-sync", on "staging"
And no worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
When the operator asks to switch to "1.3" on the page of the package "shop-flows"
Then the confirmation names "1.3", with "shop-flows.stock-sync" added, "shop-flows.returns-sync" dropped and "shop-flows.orders-sync" kept
And the packages of "staging" show "shop-flows 1.2" switched on, and no switch
When the operator confirms the switch
Then the page of the package shows "1.2" switched on, "switching to 1.3"
```

#### Scenario: Confirming in "production" needs a reason

```gherkin
Given the operator has installed "shop-flows 1.3" on the protected environment "production"
And an operator is signed in to the dashboard of "production"
When the operator confirms the switch of "shop-flows" to "1.3", giving no reason
Then the page says "production" needs a reason for every change
And the packages of "production" show no switch of "shop-flows"
```

### Requirement: A version that can't be switched on says where to fix it
The system SHALL show, instead of a confirmation, each reason a version can't be switched on, and lead to where it is fixed.

#### Scenario: A version that is not ready says why and where to fix it

```gherkin
Given the operator has installed "shop-flows 1.3", whose connection "shop-api" needs the secret "api-key", on "staging"
And the connection "shop-api" has no value for "api-key" on "staging"
And an operator is signed in to the dashboard of "staging"
When the operator asks to switch to "1.3" on the page of the package "shop-flows"
Then the operator is told the connection "shop-api" has no value for its secret "api-key"
And the operator can go on to the connection "shop-api" from there
And the operator can't confirm the switch
```

### Requirement: An operator cancels a switch, or tries a failed one again, from the page
The system SHALL let an operator cancel a switch in progress or failed, and try a failed one again, on the package's page.

#### Scenario: A failed switch is tried again, then cancelled

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And the switch of "shop-flows" to "1.3" on "staging" failed to start ten times, the last time with "no free host slot"
And an operator is signed in to the dashboard of "staging"
When the operator tries the switch again on the page of the package "shop-flows"
Then the page of the package shows "1.2" switched on, "switching to 1.3"
When the operator cancels the switch on the page of the package "shop-flows"
Then the page of the package shows "1.2" switched on and no switch
And the audit log records both, by the operator
```

### Requirement: Switching to the version already on its way changes nothing
The system SHALL leave a switch in progress as it is, its failed starts still counted, when an operator asks for the same version again.

#### Scenario: Asking twice keeps the count of failed starts

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And the operator has switched "shop-flows" to "1.3" on "staging", which has failed to start 3 times
When the operator switches "shop-flows" to "1.3" on "staging"
Then the switch of "shop-flows" to "1.3" on "staging" still counts 3 failed starts
```

### Requirement: A switch changed since the page was read is refused
The system SHALL refuse a switch, a cancel or a try again sent from a page read before someone else changed the package, say so, and show the package as it is now.

#### Scenario: The second of two operators' switches is refused

```gherkin
Given "shop-flows 1.2" is switched on on "staging"
And the operator has installed "shop-flows 1.3" and "shop-flows 1.4" on "staging"
And no worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
And the operator has the confirmation of the switch of "shop-flows" to "1.4" open
And another operator has switched "shop-flows" to "1.3" on "staging"
When the operator confirms the switch
Then the page says someone else changed the package since it was read
And the page of the package shows "1.2" switched on, "switching to 1.3"
```

### Requirement: Deliveries waiting when their flow leaves are not left waiting
The system SHALL send the deliveries still waiting of a flow the version no longer has with the new version, in order, when it still has their route, and otherwise skip them, saying why.

#### Scenario: The new version sends a delivery the old flow left waiting

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.returns-sync" on
And a delivery of the flow "shop-flows.returns-sync" on "shop-flows 1.2" is waiting to be sent
And the operator has installed "shop-flows 1.3", whose flow "shop-flows.refunds-sync" takes over the route of "shop-flows.returns-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the waiting delivery is sent once, by "shop-flows 1.3"
```

#### Scenario: A delivery whose route is gone too is skipped, saying why

```gherkin
Given "shop-flows 1.2" is switched on on "staging", with its flow "shop-flows.returns-sync" on
And a delivery of the flow "shop-flows.returns-sync" on "shop-flows 1.2" is waiting to be sent
And the operator has installed "shop-flows 1.3", which no longer has the flow "shop-flows.returns-sync", on "staging"
And a worker is running for "staging"
When the operator switches "shop-flows" to "1.3" on "staging"
Then the waiting delivery is skipped, saying its route is no longer in the code
```

### Requirement: A switch never takes fetch away from pushed data
The system SHALL refuse a switch, a switch back included, to a version whose source for a pushed dataset can't fetch one record by its key when the dataset's last recorded definition could, and say what to do: keep the fetch or put that data in a new dataset; going back, switch the flow off and publish a fix that keeps the fetch.

#### Scenario: A version whose orders can't be fetched is refused

```gherkin
Given "shop-flows 1.3" is switched on on "staging", whose orders the shop pushes as events and can fetch one by one
And the operator has installed "shop-flows 1.4", whose orders the shop can't fetch one by one, on "staging"
When the operator switches "shop-flows" to "1.4" on "staging"
Then the switch is refused, saying the orders' source must keep its fetch by key, or the data go to a new dataset
And "shop-flows 1.3" is still switched on on "staging"
```

#### Scenario: Going back to a version whose orders can't be fetched is refused

```gherkin
Given "shop-flows 1.3" was switched on on "staging", whose orders the shop pushes as events but can't fetch one by one
And "shop-flows 1.4" is switched on on "staging" since, whose orders the shop can fetch one by one
When the operator switches "shop-flows" back to "1.3" on "staging"
Then the switch is refused, saying to switch the flow off and publish a fix that keeps the orders' fetch by key
And "shop-flows 1.4" is still switched on on "staging"
```
