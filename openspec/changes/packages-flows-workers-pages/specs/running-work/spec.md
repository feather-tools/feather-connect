# Running Work

## ADDED Requirements

### Requirement: The Workers page shows who is running what
The system SHALL show anyone signed in, on the Workers page, each worker with the package versions it hosts and when it was last heard from, and each version that waiting work needs and no worker hosts, in the same words as the command line.

#### Scenario: A running worker shows with what it hosts

```gherkin
Given the project "orders" version "1.0" is recorded, its code reading 3 orders
And a worker is running for "orders"
And a viewer is signed in to the dashboard
When the viewer opens the Workers page
Then it lists one running worker hosting "orders" version "1.0", with when it was last heard from
```

#### Scenario: A version no worker hosts is pointed out on the page

```gherkin
Given the project "orders" version "1.0" is recorded, its code reading 3 orders
And a read of "orders" is waiting, and no worker is running
And a viewer is signed in to the dashboard
When the viewer opens the Workers page
Then it says no worker hosts "orders" version "1.0", which waiting work needs
```
