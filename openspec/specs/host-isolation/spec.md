# host-isolation Specification

## Purpose
A worker runs each package's code in a process of its own, its *host*. On a production worker,
one started from the product's image, each running host is also its own operating-system user,
taken from a fixed *pool of host users* for the host's life: no two running hosts share one. A
host has private working and temporary folders, holds no special right and can't gain one, and
has limits on memory, processes and open files. So one package can read neither another
package's process or folders nor the worker's own, and a package that runs away stops its own
host, not the worker. Before relying on a machine for this, the owner runs the *isolation check*
there. A worker that can't keep its hosts apart refuses to start unless the operator chooses to
run its hosts *unisolated*, which the product then shows and records. On a developer's machine,
which has no pool, hosts run as the developer. Hosts can still reach the network. Covers R2.17
and Q-10.

## Requirements

### Requirement: The owner checks a machine before relying on it
The system SHALL let the operator check whether a machine lets a worker keep its hosts apart, and say plainly which step failed and what to do when it does not.

#### Scenario: The check says why a machine can't keep hosts apart

```gherkin
Given a machine with a pool of host users that does not let the worker switch to them
When the operator runs the isolation check there
Then the check says package hosts can't run isolated on this machine, naming the step that failed
And the check says how to run the worker with its hosts unisolated on purpose
```

### Requirement: A production worker keeps its hosts apart
The system SHALL run each host of a production worker as its own user from the pool, with private folders and no special right, and show this in the list of workers.

#### Scenario: The standard setup's worker keeps its hosts apart

```gherkin
Given a new, empty Postgres 18 database
When the operator starts the standard setup on one machine
Then the list of workers shows one worker running its package hosts isolated
```

### Requirement: A worker that can't keep its hosts apart refuses to start
The system SHALL refuse to start a production worker that can't keep its hosts apart, or that would run more tasks at once than its pool has users, naming why.

#### Scenario: A worker that can't switch users does not start

```gherkin
Given a machine with a pool of host users that does not let the worker switch to them
When the operator starts a worker there
Then the worker refuses to start, naming the step that failed
And the worker says how to run its hosts unisolated on purpose
```

#### Scenario: A worker with more tasks at once than pool users does not start

```gherkin
Given a machine with a pool of 2 host users
When the operator starts a worker there that runs 4 tasks at once
Then the worker refuses to start, saying it can run at most 2 tasks at once
```

### Requirement: Running hosts unisolated is shown and recorded
The system SHALL start a worker that can't keep its hosts apart when the operator chooses to run its hosts unisolated, show this in the list of workers and on every dashboard page an operator sees, and record it in the audit log.

#### Scenario: A worker started unisolated says so

```gherkin
Given a machine with a pool of host users that does not let the worker switch to them
When the operator starts a worker there with its hosts unisolated on purpose
Then the list of workers shows the worker running its package hosts unisolated
And the audit log records that the worker started with its package hosts unisolated
```

#### Scenario: The dashboard warns that package code can read the database password

```gherkin
Given a worker runs its package hosts unisolated on purpose
When the operator opens the overview
Then the page warns that package code is not isolated and can read the worker's database password
```

### Requirement: A developer's machine runs hosts as the developer
The system SHALL run the hosts of a worker on a machine with no pool of host users as the worker's own user, and show this in the list of workers.

#### Scenario: A developer's worker runs hosts as the developer

```gherkin
Given a developer's machine, with no pool of host users
When the developer starts a worker
Then the list of workers shows the worker running its package hosts as on a developer's machine
```

### Requirement: A package that uses too much memory stops only its own host
The system SHALL stop a host whose package uses more memory than a host may, try that work again later, and keep the worker running.

#### Scenario: A read that uses too much memory is stopped alone

```gherkin
Given the read of the dataset "orders" uses more memory than a host may
When a worker runs the read
Then the read of "orders" is stopped for running out of memory, to be tried again later
And the worker is still running
```
