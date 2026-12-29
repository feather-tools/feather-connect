# releases Specification

## Purpose
A release is a version of Feather Connect that people can install without its source code: its
container image (a packaged copy of the product), its setup for one machine, and its Python packages,
which are the flow library, the server, the command line, the built-in connectors and the templates. A maintainer
makes one by putting a tag on the code: a name, such as v0.1.0, that marks that exact state of it.
Developers and servers get the packages from the product's package index: an address that lists every
release's packages. A trial release, such as 0.2.0rc1, is one made to try the next version. Covers
R15.7.

## Requirements

### Requirement: One version for everything
Everything a release publishes SHALL carry the release's version, so a person who knows one number knows them all.

#### Scenario: Release 0.1.0

```gherkin
Given the code's version is "0.1.0"
When the maintainer releases it with the tag "v0.1.0"
Then the release holds the flow library, the server, the command line, each built-in connector and each template, all at version "0.1.0"
```

### Requirement: A tag that doesn't match releases nothing
The system SHALL refuse a release whose tag is not the version of every package, naming the packages that differ.

#### Scenario: The version was not raised before the tag

```gherkin
Given the code's version is "0.1.0"
When the maintainer releases it with the tag "v0.2.0"
Then the release is refused, naming each package still at version "0.1.0"
And nothing is published
```

### Requirement: A published version never changes
The system SHALL refuse to release a version that is already published, so a version means the same thing to everyone, always.

#### Scenario: Releasing 0.1.0 a second time

```gherkin
Given version "0.1.0" is released
When the maintainer releases other code with the tag "v0.1.0"
Then the release is refused, because "0.1.0" is already published
And the package index still gives the packages first released
```

### Requirement: Notes of what is new
A release's notes SHALL list the changes merged since the release before it, and no later ones.

#### Scenario: The notes of 0.2.0

```gherkin
Given version "0.1.0" is released
And the change "Orders can be synced by their number" was merged before the tag "v0.2.0"
And the change "Orders can be paused" was merged after it
When the maintainer releases version "0.2.0"
Then its notes list "Orders can be synced by their number"
And they do not list "Orders can be paused"
```

### Requirement: Older versions stay available
The package index SHALL go on giving every version released, so a project keeps building with the version it chose.

#### Scenario: A project stays on 0.1.0 after 0.2.0 is out

```gherkin
Given versions "0.1.0" and "0.2.0" are released
And the project "shop-flows" asks for the flow library and the Postgres connector at version "0.1.0"
When the developer locks the project's libraries, fixing the exact version of each
Then both are fixed at version "0.1.0"
```

### Requirement: A trial release only for those who ask
A project SHALL get a trial release only when it asks for that version.

#### Scenario: 0.2.0 is on trial

```gherkin
Given version "0.1.0" and the trial version "0.2.0rc1" are released
And the project "shop-flows" asks for the flow library at no particular version
When the developer locks the project's libraries
Then the flow library is fixed at version "0.1.0"
```
