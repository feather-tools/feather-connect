# Package Switch

## ADDED Requirements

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
