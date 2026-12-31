# dev-loop Specification

## Purpose
A developer tries a flow while writing it. One command puts the project, as it stands, on the
developer's own hub, runs the flow there, and shows what each destination received. The hub is the
same product that test and production run, with a server and a worker, so what works on the
developer's hub works there too. The *developer's own hub* runs on their own machine and is not
protected; a *protected* environment, such as production, asks for a reason for every change. Each
try gets a version of its own, so the developer never raises the project's version to try a change.
Covers R1.4 (in part).

## Requirements

### Requirement: Try a flow in one step
The system SHALL put a developer's project on their own hub, run the flow they name, and show what each destination received.

#### Scenario: A new flow's records reach its destination

```gherkin
Given a hub of the developer's own is running, with a worker
And the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer tries the flow "orders-sync" on their hub
Then the answer says the run read 3 records, all 3 new, and its destination received all 3
And the project's version is still "0.1.0"
```

#### Scenario: A changed flow is tried again at once

```gherkin
Given a hub of the developer's own is running, with a worker
And the developer has tried the flow "orders-sync" of the project "shop-flows" on their hub
When the developer adds a fourth order and tries the flow "orders-sync" again
Then the answer says the run read 4 records, 1 new and 3 unchanged, and its destination received 1
```

### Requirement: See what a destination refused
The system SHALL show each record a destination refused in the developer's try, with the reason.

#### Scenario: A refused order is shown set aside

```gherkin
Given a hub of the developer's own is running, with a worker
And the developer has started the flow "orders-sync" in an empty folder named "shop-flows", its destination refusing record 2, because "the name is too long"
When the developer tries the flow "orders-sync" on their hub
Then the answer shows record 2 set aside, because "the name is too long"
```

### Requirement: Never on a shared server
The system SHALL refuse to try a flow on a server that is on another machine or is protected, before it sends or builds anything.

#### Scenario: A server on another machine is refused

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the environment "staging" is a server on another machine
When the developer tries the flow "orders-sync" on "staging"
Then the command fails, saying a flow is tried only on a server on this machine
And nothing was sent to "staging"
```

#### Scenario: A protected server on the same machine is refused

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And a protected server "production" is running on the developer's machine
When the developer tries the flow "orders-sync" on "production"
Then the command fails, saying "production" is protected
And no version of "shop-flows" was published to "production"
```

### Requirement: The hub's address and token come from the project's own file
The system SHALL take the address and the token of the developer's hub from the ".env" file of the project's folder when the environment gives none.

#### Scenario: A hub named in the project's file

```gherkin
Given a hub of the developer's own is running, with a worker
And the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the project's ".env" file gives the hub's address and token
When the developer tries the flow "orders-sync", with nothing about the hub in the environment
Then the answer says the run read 3 records, all 3 new, and its destination received all 3
```
