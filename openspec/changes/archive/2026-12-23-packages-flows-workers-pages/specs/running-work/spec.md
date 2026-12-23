# Running Work

## ADDED Requirements

### Requirement: The Workers page shows who is running what
The system SHALL show anyone signed in, on the Workers page, each worker as the list of workers gives it: the code version it runs, the package versions it hosts, and when it was last heard from.

#### Scenario: A running worker shows with what it hosts

```gherkin
Given a worker for the package "orders" is running
And a viewer is signed in to the dashboard
When the viewer opens the Workers page
Then it shows one running worker hosting "orders" version "1.0", heard from within the last half minute
```

### Requirement: The Workers page points out a version no worker hosts
The system SHALL say, on the Workers page, which package versions waiting work needs and no worker hosts, in the words of the list of workers.

#### Scenario: Work for an unhosted version is pointed out on the page

```gherkin
Given a read of the dataset "orders" is waiting to run on "orders" version "1.0"
And the only worker running hosts "orders" version "2.0"
And a viewer is signed in to the dashboard
When the viewer opens the Workers page
Then the page says no worker hosts "orders" version "1.0", which waiting work needs
And the list of workers says the same
```
