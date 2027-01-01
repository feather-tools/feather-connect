# documentation-site Specification

## Purpose
The documentation site is where people learn to use Feather Connect: a page that gets a developer
started, the words the hub uses, the guides for running it, and a reference for every connector (a
package that reads from or writes to one kind of system), template, command and API route. It follows the
newest code: it is published again after every change to it. Covers R15.6.

## Requirements

### Requirement: The first flow works as shown
A developer who copies the code of the getting started page SHALL have a flow that passes its check and its tests.

#### Scenario: The flow "orders-sync" from the page

```gherkin
Given the documentation site is built
When the developer starts the flow "orders-sync" in an empty folder, and puts in the code that the getting started page shows for it
Then the project's check passes
And the project's 2 tests pass
```

### Requirement: The reference says what this version does
The reference SHALL give each command's own help, and each connector's own streams (what it can read) and operations (what it can write), so a reader never looks up something the product no longer does.

#### Scenario: Looking up a command

```gherkin
Given the documentation site is built
When the reader looks up the command "fcon switch"
Then the page shows the help that "fcon switch" itself prints
```

#### Scenario: Looking up a connector

```gherkin
Given the documentation site is built
When the reader looks up the Postgres connector
Then the page lists its streams "table" and "query"
And the page lists its operations "upsert", "replace_slice" and "append"
```

### Requirement: No link leads nowhere
The system SHALL refuse to build the site while a page links to something that is not there, naming the page and the link.

#### Scenario: A link to a guide that isn't there

```gherkin
Given the getting started page links to a guide that isn't there
When a maintainer builds the documentation site
Then the build is refused, naming the getting started page and the link
```
